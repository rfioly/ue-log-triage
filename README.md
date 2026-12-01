# ue-log-triage

从 Unreal Engine 打包日志提取可定位的编译、Cook 和缺失资源诊断。相同报错合并计数，每条保留首次出现的行号和上下文。用 Python 3.10+ 运行，无运行时依赖，可在没有安装 UE 的机器上分析日志。

Find actionable Unreal Engine packaging diagnostics with line numbers, surrounding context, and counts of repeated messages. Runs offline with Python 3.10+.

[![CI](https://github.com/rfioly/ue-log-triage/actions/workflows/ci.yml/badge.svg)](https://github.com/rfioly/ue-log-triage/actions/workflows/ci.yml)

## 安装与试跑

```sh
git clone https://github.com/rfioly/ue-log-triage.git
cd ue-log-triage
python -m pip install .
ue-log-triage examples/packaging.log
```

也可以在仓库根目录直接运行 `python -m ue_log_triage examples/packaging.log`。示例日志由虚构项目的诊断拼成，覆盖四条可定位的结果。输出摘要如下，每条结果随后附原始日志上下文。

```text
[error] compile, line 3 (x1)
[error] cook, line 5 (x1)
[error] missing_asset, line 6 (x1)
[warning] missing_asset, line 10 (x2)
```

## 分析自己的日志

可以从编辑器的 **Show Output Log** 复制打包输出并保存成文件，也可以传入已有的 AutomationTool 日志。路径含空格时用引号包起来。[Epic 官方打包文档](https://dev.epicgames.com/documentation/en-us/unreal-engine/packaging-your-project)

```sh
ue-log-triage "Saved/Logs/MyProject.log" --context 4
ue-log-triage "Packaging.log" --format json --fail-on-findings
```

- `--context N` 设置报错前后各保留多少行，默认为 2。设为 0 时仍保留报错行。
- `--format json` 生成便于 CI 或其他脚本读取的报告，参见下方的 JSON 报告格式。
- 用 `-` 作为日志路径可从标准输入读取。默认识别 UTF-8 和带 BOM 的 UTF-16／UTF-32，其他编码可用 `--encoding` 指定，例如 `--encoding gb18030`。
- 退出码 `0` 表示分析完成。带 `--fail-on-findings` 时，只要报告包含诊断（包括警告），就返回 `1`。参数、读取或解码错误返回 `2`。

## JSON 报告格式

报告包含 `schema_version`（当前为 `1`）、`source` 和 `findings`。每条诊断包含 `category`、`severity`、`message`、`line`、`count`、`context`、`details` 和 `assets`。`line` 是首次出现的行号，从 1 开始。`context` 中的每项包含原始 `line` 和 `text`。

以下是报告中一条 Cook 诊断的 `assets` 字段。[Epic 的跨行 Cook 日志示例](https://issues.unrealengine.com/issue/UE-348945)

```json
{
  "paths": ["/Game/Maps/Demo", "/MyPlugin/Props/DemoCrate"],
  "source_package": "/Game/Maps/Demo",
  "target_package": "/MyPlugin/Props/DemoCrate",
  "referenced_object": "/MyPlugin/Props/DemoCrate.DemoCrate:Child"
}
```

`paths` 依首次出现顺序列出去重后的包路径，移除对象和子对象后缀。`source_package`、`target_package` 和 `referenced_object` 取自带相应标签的日志行，缺失时为 `null`。`referenced_object` 保留日志中的对象及子对象后缀。解析器支持 `/Game`、`/Engine`，以及在包名、资源名或导出文本等明确语境中出现的插件挂载路径。找到的路径可用于编辑器定位，资源状态仍需在项目里核实。

Python 脚本也可直接生成同一格式的报告。

```python
from ue_log_triage import make_report, read_log

with open("Packaging.log", "rb") as log:
    report = make_report(read_log(log, encoding=None, context_size=2), "Packaging.log")
```

## 识别范围

| 分类 | 识别示例 |
| --- | --- |
| `compile` | MSVC、Clang、链接器错误，以及 UE 的 Blueprint 或 Shader 编译报错 |
| `cook` | `LogCook: Error`，例如写入 cooked package 失败 |
| `missing_asset` | 资源或包无法加载，以及包含 Source package、Target package、Referenced object 的跨行 Cook 报错 |
| `packaging` | UAT 非零退出码、`Unknown Cook Failure` 等汇总信息。在缺少可定位的错误时显示 |

报告优先显示错误，再显示警告。这是基于常见 UE 英文日志格式的规则匹配。遇到新格式时可以回看完整日志。

```sh
python -m unittest discover -s tests -v
```
