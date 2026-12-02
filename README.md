# ClaimTether

离线研究证据审阅工作台。样本为虚构的城市步道热环境研究。需要 Python 3.11 或更高版本，依赖均来自标准库。

```sh
python -m claimtether --port 8080
```

打开 http://127.0.0.1:8080 。原文已填入两条示例结论。拆分后分别保存“成人步道”和“学校步道”的核验范围，并保留配对测量、2°C 阈值。检索最新论文时，成人组的刊行版给出 0.8°C 反证，2.6°C 的观察研究和学校亚组只作为背景。学校组有 3.1°C 及 4.5°F 温差的支持证据。将成人范围改为其他没有相符证据的指标后，系统显示未获支持。勾选背景引文，填写人工裁决理由并保存，可下载带原文和版次的审阅记录。

石径研究也可选预印本，其成人效应为 2.4°C。新版运行会替换工作台上的当前运行，旧审阅仍可经原下载地址打开。文稿编号可在工作台重新打开；文稿、运行、历史审阅默认落在当前目录的 SQLite 文件。用 `--db` 改用指定路径，或用 `--corpus` 指向同格式的自有合成材料。服务面向本地单机研究工作台。

## HTTP 操作

- `POST /api/manuscripts` 接收 `source`，返回文稿、声明和修订号。
- `GET /api/manuscripts/{id}` 恢复工作台。 `GET /api/editions` 列出当前资料库的版次。
- 向 `/api/manuscripts/{id}/claims/{claim}/scope` 提交 `revision` 和结构化字段 `population`、`intervention`、`comparator`、`outcome`、`method`、`unit`、`threshold`。效应约定为“至少达到该值”，阈值以十进制字符串输入。
- 向同一路径的 `check` 提交 `revision` 和可选 `pins` 字典（论文 ID → 版次 ID）。匹配范围的证据可支持或反驳阈值；不匹配的记录保留为背景。人群和方法等维度按规范标识精确比较，温差、相对变化和百分点分别核验。
- 向同一路径的 `review` 提交 `revision`、`run_id`、`verdict`、`reason` 和候选键组成的 `citations`。未获支持可引用背景材料。存在同范围反证时，支持裁决须报告冲突。
- `GET /api/reviews/{id}/export` 下载审阅快照。位置是原文的字符半开区间，原段落和 SHA-256 同包保存。

## 论文更正影响核对

论文更正表中一个数据行（效应值被改写）后，用更正影响清单扫描 SQLite 中**全部已发审阅**，回答“哪些已审声明需要重新核对”。清单每条都把更正行与改写效应值指回原审阅选中的**具体引文**（`original_citation`，含 key、半开区间、原文、段落 SHA-256、效应值），并给出四种对应状态：

- `basis_changed`（效应值改写，结论依据改变）：引文就是被更正行，按更正后语料用声明范围重算 support/refute（如 0.8°C 反证 → 2.1°C 支持 2°C 阈值）。必须重新核对。
- `moved`（仅位置变动、文字与含义未变）：原引文在更正后版次中唯一逐字命中但跨度偏移，仍可作为已审依据，清单附新锚点 `reanchored`。
- `unchanged`：逐字与位置均未变。
- `manual_location`（待人工定位）：原引文在更正后原文中零命中或多处命中无法唯一对应（或更正行在更正后语料中缺失），附候选位置。

`basis_changed` 与 `manual_location` 属于阻断状态：`Workspace.decide` 会拒绝用当前运行里的旧引文再次签审（HTTP 409），提示按更正后原文重新检索；`moved`/`unchanged` 不阻断。已发审阅是不可变快照，更正后仍可经原 `/api/reviews/{id}/export` 按原引用回看，`export_review` 只校验快照自洽、不依赖当前语料。

更正包为两份同格式 JSON：更正后语料（`studies.json` 同构）与更正通知（`{"corrections":[{"id","study","edition","row","old_effect","new_effect","unit"?,...}]}`）。仓库自带示例：`fixtures/correction/studies_corrected.json`（stonewalk 刊行版成人行 0.8→2.1°C，学校行仅随排版移位）与 `fixtures/correction/corrections.json`。

```sh
# 命令行直接出清单（读取已有工作台 SQLite）
python -m claimtether impact --db claimtether.sqlite3 \
  --corpus fixtures/correction/studies_corrected.json \
  --corrections fixtures/correction/corrections.json [--out impact.json]

# 用更正后语料 + 更正通知启动工作台；前端“论文更正影响清单”面板可上传更正包或读取服务端登记
python -m claimtether --port 8080 \
  --corpus fixtures/correction/studies_corrected.json \
  --corrections fixtures/correction/corrections.json
```

新增 HTTP 接口：`GET /api/impact[?correction=id]`（基于已登记/启动通知）、`POST /api/impact`（body 为 `{"corrections":[...], "corpus": <studies.json 对象>}` 的临时分析，不落库）、`GET/POST /api/corrections`（登记通知，POST 可带 `studies` 更正语料）、`GET /api/reviews`（全部已发审阅摘要）。可编程入口为 `claimtether.correction`（`CorrectionNotice`、`load_corrections`、`match_citation`、`build_impact_report`、`Workspace.impact_report`），`claimtether.impact` 与 `claimtether.corrections` 为同名再导出。`python scripts/demo_correction.py` 会播种 README 中的两条示例审阅并打印完整影响清单。

默认适配器从确定性规则生成声明及候选建议。集成方可在构造 `Workspace` 时替换实现 `TextAdapter` 的实例；建议必须来自本次检索，且引文、跨度与证据库一致。候选给出后，适用性判断、审阅落库和导出不依赖生成适配器。

## 基线检查

从仓库根目录执行 `python -m unittest discover -s tests -v`。测试使用临时 SQLite、已提供的样本库和本地 HTTP 端口。
