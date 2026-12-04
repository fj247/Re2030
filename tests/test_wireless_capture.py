import json
from pathlib import Path
import tempfile
import time
import unittest

from sim2030.presentation.server import PresentationServer
from sim2030.wireless_capture import CaptureManager, read_json, write_json

ROOT = Path(__file__).resolve().parents[1]
NORMAL = b'111122223333'
MIXED = b'aaaabbbb'


class ReplayFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / 'captures'
        self.clock = 0
        self.manager = CaptureManager(self.root / 'state', clock=lambda: self.clock)
        self.addCleanup(self.manager.close)
        self.normal = self.root / 'normal.bin'
        self.mixed = self.root / 'mixed.bin'
        self.normal.write_bytes(NORMAL)
        self.mixed.write_bytes(MIXED)
        self.config = dict(normal=str(self.normal), mixed=str(self.mixed),
                           sample_rate_hz=1000, volume_bytes=80, matlab_mode="batch")
        write_json(self.manager.directory / 'replay.json', self.config)
        self.manager.configure({'output_directory': str(self.output)})

    def wait_until(self, condition):
        deadline = time.monotonic()+2
        while not condition():
            if time.monotonic() >= deadline:
                self.fail('background operation did not finish')
            time.sleep(.005)

    def advance(self, milliseconds, total_bytes):
        with self.manager.condition:
            self.clock += milliseconds * 1_000_000
            self.manager.condition.notify_all()
        self.wait_until(lambda: self.manager.current['bytes'] == total_bytes)

    def test_pause_switch_loop_and_tail_preserve_stream(self):
        self.manager.start('run')
        self.advance(4, 16)
        self.manager.pause()
        self.clock += 10**9
        self.assertEqual(self.manager.current['bytes'], 16)
        self.manager.start('run')
        self.advance(1, 20)
        self.manager.switch(mixed=True)
        self.advance(7, 48)
        self.manager.switch(mixed=False)
        self.advance(10, 88)
        self.manager.stop()
        folder = self.manager.current['directory']
        volumes = sorted(folder.glob('*.iq.i16'))
        self.assertEqual([p.stat().st_size for p in volumes], [80, 8])
        expected = (NORMAL*2)[:20]+(MIXED*4)[:28]+(NORMAL*4)[:40]
        self.assertEqual(b''.join(p.read_bytes() for p in volumes), expected)
        self.assertEqual(read_json(folder / 'manifest.json')['sample_count'], 22)
        self.assertEqual(list(folder.glob('*.partial')), [])

    def test_new_run_starts_at_head_and_uses_updated_saved_directory(self):
        self.manager.start('first')
        self.advance(5, 20)
        first = self.manager.current['directory']
        new_root = self.root / 'new'
        self.manager.configure({'output_directory': str(new_root)})
        self.manager.prepare_new_run()
        self.manager.start('second')
        self.advance(1, 4)
        self.manager.stop()
        second = self.manager.current['directory']
        self.assertEqual(second.parent, new_root)
        self.assertEqual(first.parent, self.output)
        self.assertEqual(next(second.glob('*.iq.i16')).read_bytes(), NORMAL[:4])
        another = CaptureManager(self.manager.directory)
        self.addCleanup(another.close)
        self.assertEqual(another.snapshot()['settings']['output_directory'], str(new_root))

    def test_invalid_input_prevents_run_start(self):
        self.normal.write_bytes(b'abc')
        with self.assertRaisesRegex(ValueError, '输入格式'):
            self.manager.start('invalid')
        self.assertIsNone(self.manager.current)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_desktop_can_connect_after_monitoring_starts_without_launching_matlab(self):
        from unittest.mock import patch

        self.config['matlab_mode'] = 'desktop'
        write_json(self.manager.directory / 'replay.json', self.config)
        with patch('sim2030.matlab_worker.subprocess.Popen') as launch:
            self.manager.start('run')
            self.advance(20, 80)
            self.wait_until(lambda: self.manager.snapshot()['monitor']['analysis'] == 'waiting_connection')
            self.advance(20, 160)
            progress = self.manager.snapshot()['monitor']
            self.assertEqual((progress['bytes'], progress['volumes']), (160, 2))
            self.assertIsNone(self.manager.snapshot()['chart_version'])
            session = read_json(self.manager.directory / 'desktop-session.json')
            mailbox = self.manager.directory / 'workers' / session['worker_id']
            write_json(mailbox / 'ready.json', {'ready': True})
            self.wait_until(lambda: (mailbox / 'command.json').is_file())
            command = read_json(mailbox / 'command.json')
            request = read_json(command['requestFile'])
            self.assertTrue(request['source'].endswith('segment_000001.iq.i16'))
            self.assertEqual(command['entry'], 'gps_capture_analyze')
            chart = {'kind': 'test'}
            write_json(request['result'], {'spectrum': chart, 'search': chart, 'correlation': chart})
            write_json(mailbox / (command['id'] + '.json'), {'exitCode': 0})
            self.wait_until(lambda: self.manager.snapshot()['chart_version'] == 'segment_000001.iq.i16')
            launch.assert_not_called()

    def test_analysis_failure_does_not_stop_saving(self):
        self.config['matlab'] = str(self.root / 'missing-matlab')
        write_json(self.manager.directory / 'replay.json', self.config)
        self.manager.start('run')
        self.advance(20, 80)
        self.wait_until(lambda: self.manager.snapshot()['monitor']['analysis'] == 'failed')
        self.advance(5, 100)
        self.manager.stop()
        self.assertTrue(read_json(self.manager.current['directory'] / 'manifest.json')['complete'])

    def test_analysis_coalesces_pending_representative_volumes(self):
        import threading
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        seen = []

        def fake_analyze(task, source):
            seen.append(source.name)
            if len(seen) == 1:
                started.set()
                release.wait(3)
            chart = {'kind': 'test'}
            return {'spectrum': chart, 'search': chart, 'correlation': chart, 'version': source.name}

        self.manager._analyze_volume = fake_analyze
        self.manager.start('run')
        self.advance(20, 80)
        self.assertTrue(started.wait(2))
        self.assertIsNone(self.manager.snapshot()['chart_version'])
        self.advance(400, 1680)
        self.manager.stop()
        release.set()
        self.wait_until(lambda: self.manager.snapshot()['chart_version'] == 'segment_000021.iq.i16')
        self.assertEqual(seen, ['segment_000001.iq.i16', 'segment_000021.iq.i16'])


class ReplayApiTest(unittest.TestCase):
    def test_save_gate_and_scene_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            server = PresentationServer(str(ROOT / 'scenarios'), str(root / 'runs'))
            self.addCleanup(server.close)
            try:
                def post(route, data):
                    return server.handle_request('POST', route, json.dumps(data).encode())[1]

                def load(scenario):
                    return post('/api/runs', {'scenario_id': scenario})['run_id']

                def operation(run, **data):
                    return post(f'/api/runs/{run}/operations', data)

                timing = load('substation-time-attack')
                denied = operation(timing, target_asset_id='run', operation_type='start')
                self.assertEqual(denied['status'], 'rejected')
                self.assertIn('保存位置', denied['reason'])
                self.assertEqual(server.application.status, 'ready')
                for name, data in [('normal', NORMAL), ('mixed', MIXED)]:
                    (root / name).write_bytes(data)
                write_json(server.capture.directory / 'replay.json',
                           dict(normal=str(root / 'normal'), mixed=str(root / 'mixed'),
                                sample_rate_hz=1000, volume_bytes=80))
                post('/api/wireless/settings', {'output_directory': str(root / 'capture')})
                self.assertEqual(operation(timing, target_asset_id='run', operation_type='start')['status'], 'accepted')
                self.assertIs(server.capture.source, server.capture.inputs[0])
                self.assertEqual(operation(timing, target_asset_id='time_attack_node',
                                           action_type='start_attack')['status'], 'accepted')
                self.assertIs(server.capture.source, server.capture.inputs[1])
                self.assertEqual(operation(timing, target_asset_id='time_attack_node',
                                           action_type='stop_attack')['status'], 'accepted')
                self.assertIs(server.capture.source, server.capture.inputs[0])
                live = load('substation-live')
                self.assertIsNone(server.capture.current)
                self.assertEqual(operation(live, target_asset_id='run', operation_type='start')['status'], 'accepted')
                self.assertIsNone(server.capture.current)
            finally:
                server.close()
