# 授时场景无线信号监测

本功能适用于 `substation-time-attack`，使用本地接收端 I/Q 数据驱动仿真检测节点。MATLAB R2024a 在后台分析已经关闭的分卷。

## Windows 配置

在仓库根目录执行：

```powershell
python main.py --ui --scenario scenarios/substation-live.json --output runs --port 8000
```

然后在 `runs/.wireless/replay.json` 保存部署配置。JSON 路径可使用正斜杠：

```json
{
  "normal": "D:/GNSS/normal.bin",
  "mixed": "D:/GNSS/mixed-receiver-recording.bin",
  "sample_rate_hz": 25000000,
  "byte_order": "ieee-le",
  "volume_bytes": 5000000,
  "matlab": "D:/Matlab/Matlab/bin/matlab.exe"
}
```

- 两个输入均须为无头、带符号 16 位交错 I/Q 文件，每复样点 4 字节。保存路径按原始字节写出。仅分析阶段按 `byte_order` 解码。根据数据提供方的格式资料确认采样率和字节序。上面的字节序为配置示例，需用实物确认。
- 更换输入时，将 `normal` 和 `mixed` 改为新文件的绝对路径，然后重新创建场景。两个输入须使用相同采样格式。混合输入应是接收端已经记录的数据。现有分析器支持 GPS L1 C/A 的近零中频复数基带，分析使用起始 20 毫秒。
- 默认分卷 5,000,000 字节，对应 25 MHz 下约 50 毫秒。容量须为 4 的倍数并容纳至少 20 毫秒。实际输入为每秒 100 MB，保存完整一小时约需 360 GB。
- 在页面加载“变电站授时攻击场景”，打开检测节点并保存可写绝对目录，再点击“开始推演”。目录设置随服务重启保留，每次开始推演前校验。每轮在该目录下建立独立子目录。修改保存目录后，新设置从下一轮生效。
- 推演开始收到正常输入。手动开始和结束攻击分别从对应输入头部开始接收。暂停保留当前样点位置。停止推演保留末卷。保存按实际经过时间推进，倍速独立。已保存数据的格式和样点总量可在本轮 `manifest.json` 查看。
- 第 1、11、21… 卷供绘图。后台分析忙时合并后续请求，三张图一起替换。首卷不足 20 毫秒时，功率谱仍可显示。若分析失败，请检查本轮 `capture.log`、`analysis/analysis.log` 或 `runs/.wireless/workers/` 中的日志。此时保存工作仍可继续。

## 测试

```bash
python -m unittest tests.test_wireless_capture tests.test_matlab_worker tests.test_time_attack_scenario
node --test tests/test_wireless_view.cjs
```
