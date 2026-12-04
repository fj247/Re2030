"""Local receive-only monitoring for the timing scenario."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from sim2030.matlab_worker import MatlabWorker

MATLAB_SOURCE = Path(__file__).resolve().parents[1] / 'matlab' / 'beidou_b1i'
SAMPLE_BYTES = 4
BLOCK_BYTES = 256 * 1024


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return default


def write_json(path, value):
    path = Path(path)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, path)


def default_matlab():
    found = shutil.which('matlab')
    if found:
        return found
    if os.name == 'nt':
        candidate = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'MATLAB/R2024a/bin/matlab.exe'
        if candidate.is_file():
            return str(candidate)
    return ''


class CaptureManager:
    """Copy local interleaved I/Q into closed volumes, paced by active wall time."""

    def __init__(self, state_directory, clock=time.monotonic_ns):
        self.directory = Path(state_directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        settings = read_json(self.directory / 'settings.json')
        self.settings = settings if isinstance(settings, dict) else {}
        self.clock = clock
        self.condition = threading.Condition()
        self.closed = False
        self.current = None
        self.inputs = []
        self.source = None
        self.volume = None
        self.pending = None
        self.worker = None
        self.worker_factory = MatlabWorker
        self.writer = threading.Thread(target=self._copy, daemon=True)
        self.analyzer = threading.Thread(target=self._analyze, daemon=True)
        self.writer.start()
        self.analyzer.start()

    @staticmethod
    def _output(value):
        if not isinstance(value, str) or not value.strip() or not Path(value).is_absolute():
            raise ValueError('请先为检测节点设置保存位置（绝对路径）')
        return Path(value).resolve()

    def configure(self, values):
        directory = self._output(values.get('output_directory'))
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=directory):
            pass
        with self.condition:
            settings = {**self.settings, 'output_directory': str(directory)}
            write_json(self.directory / 'settings.json', settings)
            self.settings = settings
            return self.snapshot()

    def prepare_new_run(self):
        with self.condition:
            self.stop()
            self.current = None
            self.pending = None

    def start(self, run_id, paused=False):
        with self.condition:
            if self.current:
                if self.current['phase'] == 'paused' and not paused:
                    self.current['phase'] = 'running'
                    self.origin = self.clock()
                    self.origin_bytes = self.current['bytes']
                    self.condition.notify_all()
                return
            root = self._output(self.settings.get('output_directory'))
            config = read_json(self.directory / 'replay.json')
            if not isinstance(config, dict):
                raise ValueError('检测节点的后台配置未就绪')
            rate = config.get('sample_rate_hz', 25_000_000)
            volume_size = config.get('volume_bytes', 5_000_000)
            byte_order = config.get('byte_order', 'ieee-le')
            matlab_mode = config.get('matlab_mode', 'desktop' if os.name == 'nt' else 'batch')
            if matlab_mode not in ('desktop', 'batch'):
                raise ValueError('后台分析连接模式无效')
            if type(rate) is not int or rate < 1000 or rate % 1000:
                raise ValueError('后台监测采样率须为 1000 Hz 的整数倍')
            if type(volume_size) is not int or volume_size % SAMPLE_BYTES or volume_size < rate // 50 * SAMPLE_BYTES:
                raise ValueError('后台分卷容量须与复样点对齐，并至少容纳 20 毫秒样本')
            if byte_order not in ('ieee-le', 'ieee-be'):
                raise ValueError('后台监测字节序配置无效')
            streams = []
            try:
                for kind in ('normal', 'mixed'):
                    value = config.get(kind)
                    if not isinstance(value, str) or not Path(value).is_absolute() or not Path(value).is_file():
                        raise ValueError('检测节点的后台输入未就绪，请检查部署配置')
                    stream = open(value, 'rb')
                    streams.append(stream)
                    size = os.fstat(stream.fileno()).st_size
                    if not size or size % SAMPLE_BYTES:
                        raise ValueError('检测节点的后台输入格式无效')
                folder = root / ('capture_' + uuid.uuid4().hex)
                folder.mkdir()
            except (ValueError, OSError):
                for stream in streams:
                    stream.close()
                raise
            self.inputs = streams
            self.source = streams[0]
            self.volume_size = volume_size
            self.origin = self.clock()
            self.origin_bytes = 0
            self.current = dict(run_id=run_id, directory=folder, phase='paused' if paused else 'running',
                                bytes=0, volumes=0, volume_bytes=0, charts=None,
                                analysis='waiting', error='', rate=rate, byte_order=byte_order,
                                matlab_mode=matlab_mode,
                                matlab=config.get('matlab') or self.settings.get('matlab') or default_matlab())
            self.condition.notify_all()

    def pause(self):
        with self.condition:
            if self.current and self.current['phase'] == 'running':
                self.current['phase'] = 'paused'

    def switch(self, mixed):
        with self.condition:
            if self.inputs:
                self.source = self.inputs[int(mixed)]
                try:
                    self.source.seek(0)
                except OSError as exc:
                    self.current['error'] = '检测节点切换失败'
                    self._log_error(exc)
                    self._finish('failed')
                    return
                self.origin = self.clock()
                self.origin_bytes = self.current['bytes']
                self.condition.notify_all()

    def stop(self):
        with self.condition:
            if self.inputs:
                self._finish('finished')

    def _finish(self, phase):
        try:
            self._close_volume()
        except OSError as exc:
            self.current.update(error='检测数据收尾失败', phase='failed')
            write_error = exc
        else:
            self.current['phase'] = phase
            write_error = None
        finally:
            for stream in self.inputs:
                stream.close()
            self.inputs = []
            self.source = None
        if write_error:
            self._log_error(write_error)
        task = self.current
        try:
            write_json(task['directory'] / 'manifest.json', {
                'schema': 'detector-iq-i16-v1',
                'run_id': task['run_id'],
                'sample_rate_hz': task['rate'],
                'format': 'interleaved signed int16 I,Q',
                'byte_order': task['byte_order'],
                'sample_count': task['bytes'] // SAMPLE_BYTES,
                'closed_volumes': task['volumes'],
                'complete': task['phase'] == 'finished',
            })
        except OSError as exc:
            task.update(error='检测数据收尾失败', phase='failed')
            self._log_error(exc)

    def _log_error(self, exc):
        try:
            with (self.current['directory'] / 'capture.log').open('a', encoding='utf-8') as log:
                print(str(exc), file=log)
        except OSError:
            pass

    def _close_volume(self):
        if not self.volume:
            return
        task = self.current
        path = Path(self.volume.name)
        stream, self.volume = self.volume, None
        stream.close()
        if path.stat().st_size != task['volume_bytes'] or task['volume_bytes'] % SAMPLE_BYTES:
            raise OSError('分卷字节数或复样点边界校验失败')
        if not task['volume_bytes']:
            path.unlink()
            return
        closed = path.with_suffix('')
        path.rename(closed)
        task['volumes'] += 1
        task['volume_bytes'] = 0
        if (task['volumes'] - 1) % 10 == 0:
            # Guarantee the first representative, then coalesce newer requests.
            if task['volumes'] == 1:
                task['first'] = closed
            else:
                self.pending = closed
            if task['analysis'] in {'waiting', 'ready'}:
                task['analysis'] = 'queued'
            self.condition.notify_all()

    def _copy(self):
        while True:
            with self.condition:
                if self.closed:
                    return
                task = self.current
                if not task or task['phase'] != 'running':
                    self.condition.wait()
                    continue
                elapsed = self.clock() - self.origin
                target = self.origin_bytes + elapsed * task['rate'] // 10**9 * SAMPLE_BYTES
                count = min(target - task['bytes'], self.volume_size - task['volume_bytes'], BLOCK_BYTES)
                if count < SAMPLE_BYTES:
                    self.condition.wait(.005)
                    continue
                try:
                    block = self.source.read(count)
                    if not block:
                        self.source.seek(0)
                        block = self.source.read(count)
                    if not block or len(block) % SAMPLE_BYTES:
                        raise OSError('输入文件为空或样点不完整')
                    if self.volume is None:
                        path = task['directory'] / f"segment_{task['volumes']+1:06d}.iq.i16.partial"
                        self.volume = path.open('xb', buffering=0)
                    written = self.volume.write(block)
                    task['volume_bytes'] += written
                    task['bytes'] += written
                    if written != len(block):
                        raise OSError('未能完整写入数据块')
                    if task['volume_bytes'] == self.volume_size:
                        self._close_volume()
                except OSError as exc:
                    task['error'] = '检测数据保存失败'
                    self._log_error(exc)
                    self._finish('failed')
            # Release the condition between blocks even when storage falls behind.
            time.sleep(0)

    def _analyze(self):
        while True:
            with self.condition:
                if self.closed:
                    return
                task = self.current
                source = (task.pop('first', None) if task else None)
                if source is None:
                    source, self.pending = self.pending, None
                if source is not None and task.get('analysis_blocked'):
                    source = None
                if source is None:
                    if self.worker:
                        try:
                            (self.worker.directory / 'LEASE').touch()
                        except OSError:
                            self.worker.close()
                            self.worker = None
                    self.condition.wait(2)
                    continue
            try:
                charts = self._analyze_volume(task, source)
            except (ValueError, OSError, TypeError) as exc:
                with self.condition:
                    if self.current is task:
                        task['analysis'] = 'failed'
                        self._log_error(exc)
            else:
                with self.condition:
                    if self.current is task and charts is not None:
                        if charts['search'] or task['charts'] is None:
                            task['charts'] = charts
                        task['analysis'] = 'working' if self.pending else 'ready'

    def _analyze_volume(self, task, source):
        desktop = task['matlab_mode'] == 'desktop'
        executable = None if desktop else task['matlab']
        if not desktop and (not isinstance(executable, str) or not Path(executable).is_file()):
            raise ValueError('未配置可用的 MATLAB')
        directory = task['directory'] / 'analysis'
        directory.mkdir(exist_ok=True)
        request = directory / 'request.json'
        result = directory / (source.name + '.json')
        write_json(request, dict(taskDirectory=str(directory), source=str(source),
                                 result=str(result), sampleRateHz=task['rate'],
                                 byteOrder=task['byte_order']))
        if self.worker and (self.worker.desktop != desktop or self.worker.executable != executable
                            or self.worker.stopping):
            self.worker.close()
            self.worker = None
        if not self.worker:
            worker_id = uuid.uuid4().hex
            self.worker = self.worker_factory(self.directory / 'workers' / worker_id,
                                              executable, MATLAB_SOURCE, 'analysis', desktop=desktop)
            if desktop:
                write_json(self.directory / 'desktop-session.json', {'worker_id': worker_id})
        while not self.closed:
            with self.condition:
                if self.current is not task:
                    return None
                phase = self.worker.status()['phase']
                task['analysis'] = 'working' if phase == 'ready' or not desktop else 'waiting_connection'
            (self.worker.directory / 'LEASE').touch()
            if phase == 'ready':
                break
            if phase == 'failed':
                task['analysis_blocked'] = True
                error = self.worker.status()['error']
                self.worker.close()
                raise ValueError(error)
            time.sleep(.2)
        if self.closed:
            return None
        try:
            code = self.worker.run(request, 'gps_capture_analyze', directory / 'analysis.log')
        except ValueError:
            if self.worker.status()['phase'] != 'ready':
                self.worker.close()
            raise
        if code:
            raise ValueError('监测数据分析失败，请查看 analysis.log')
        charts = read_json(result)
        if not isinstance(charts, dict) or 'spectrum' not in charts or 'search' not in charts or 'correlation' not in charts:
            raise ValueError('监测图表结果无效')
        return {**charts, 'version': source.name}

    def snapshot(self, include_charts=False):
        with self.condition:
            task = self.current
            return {'settings': {'output_directory': self.settings.get('output_directory', '')},
                    'monitor': {key: task[key] for key in ('run_id', 'phase', 'analysis', 'error',
                                                            'bytes', 'volumes')} if task else None,
                    'chart_version': task['charts']['version'] if task and task['charts'] else None,
                    **({'charts': task['charts'] if task else None} if include_charts else {})}

    def pick_directory(self):
        if os.name != 'nt':
            raise ValueError('本机目录选择窗口仅支持 Windows；可直接输入绝对路径')
        script = "import tkinter as t;from tkinter import filedialog;r=t.Tk();r.withdraw();print(filedialog.askdirectory(title='选择检测数据保存目录'));r.destroy()"
        try:
            result = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], capture_output=True, encoding='utf-8', timeout=120)
        except subprocess.TimeoutExpired as exc:
            raise ValueError('目录选择超时，请重试或直接输入路径') from exc
        if result.returncode:
            raise ValueError('无法打开本机目录选择窗口，请直接输入绝对路径')
        return result.stdout.strip()

    def close(self):
        with self.condition:
            if self.closed:
                return
            self.stop()
            self.closed = True
            self.condition.notify_all()
        self.writer.join()
        if self.worker:
            self.worker.close()
        self.analyzer.join(timeout=2)
        if self.worker:
            self.worker.close()
