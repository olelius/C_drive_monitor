# CDriveMonitor

CDriveMonitor 是一个面向 Windows 10/11 的 C 盘空间增长监控与分析工具。它通过首次完整扫描建立基线，日常读取 NTFS USN Change Journal 做增量更新，并定期执行完整校准。

项目只采集路径、大小、时间、文件属性等元数据，不读取或上传文件内容。对 `C:\` 始终保持只读；清理、迁移和 Junction 操作不属于自动监控流程。

## 主要能力

- 记录 C 盘卷级已用和可用空间。
- 追踪文件与目录相对上次有效运行的变化。
- 在 USN Journal 断档、身份变化或状态不可信时自动回退到完整扫描。
- 不递归 Junction、符号链接和挂载点等重解析点。
- 生成中文 Markdown 报告以及 CSV、JSON 结构化结果。
- 区分清理候选、配置迁移候选、Junction 候选、系统管理项和待人工确认项。
- 使用 SQLite 事务、数据库备份、运行锁和原子文件替换保护一致性。

Junction 规则不会建议联接整个 `AppData`、`Local` 或 `Roaming`。默认只把 `Local`/`Roaming` 下一级的应用边界目录作为高风险候选，例如选择 `Roaming\Tencent`，而不重复推荐它内部的后代。已是 Junction 等重解析点的目录只记录、不递归、也不再次推荐。候选还必须达到大小门槛、避开系统/UWP/临时目录黑名单，并由人工验证软件退出、官方迁移方式、权限保留和回滚方案。

完整设计、安全边界和验收标准参见 [DESIGN.md](DESIGN.md)。

## 环境

- Windows 10/11
- C 盘为 NTFS
- Windows PowerShell 5.1 或更高版本
- Python 3.11 或兼容版本

项目不要求 PowerShell 7，也不依赖第三方 Python 包。

读取 USN Journal 记录通常需要能够读取卷句柄的提升权限。普通用户会话无法读取时，程序会记录真实权限错误并回退完整扫描；不会为了启用增量而修改磁盘权限或静默提权。

## 初始化

在 Windows PowerShell 中执行：

```powershell
Set-Location F:\CDriveMonitor
.\scripts\setup.ps1
```

初始化脚本会在项目目录中创建独立的 `.venv`。它不会修改 C 盘中的文件。

## 手动运行

```powershell
.\scripts\run-monitor.ps1
```

强制执行完整扫描：

```powershell
.\scripts\run-monitor.ps1 -ForceFull
```

首次完整扫描可能持续较长时间。运行期间的中间状态只写入 `F:\CDriveMonitor`，失败不会覆盖上一份有效报告。

## 输出

- `reports\latest.md`：最新中文报告。
- `reports\history\YYYY-MM-DD-HHmmss.md`：历史报告。
- `exports\latest-growth.csv`：增长明细。
- `exports\latest-summary.json`：结构化摘要。
- `data\monitor.db`：当前文件状态和历史运行记录。
- `data\state.json`：USN 连续性状态。
- `logs\monitor-YYYY-MM-DD.log`：运行日志。

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试只在临时目录中创建数据，不会扫描或修改 C 盘。
