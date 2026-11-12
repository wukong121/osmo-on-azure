# 合规感知调度：按数据的合规级别决定在哪里计算

> 状态（2026-11-12）：已在 westus3 端到端验证。受限数据只能在 Azure 资源池上处理，派发到其他云的作业在提交前就被拒绝；在 Azure 侧用 Azure AI Language 和 Azure AI Face 脱敏后登记为新的数据版本，才能派发到其他云和本地资源池；回传的结果附带清单，可追溯到输入数据。

## 1. 问题

[混合云流水线](hybrid-robot-pipeline.md) 让 OSMO 把作业派发到 Azure、其他云和本地机房。数据和算力不在同一个法域时，**作业读取数据，本身就构成数据跨境**：数据存放在哪里并不是关键，作业会把输入下载到所在节点上处理。结果回传则是反向的跨境：

| 数据流 | 典型内容 | 合规关注点 |
|---|---|---|
| 存储所在地 → 外部算力 | 训练数据（例如从第三方采购、含个人信息的机器人数据） | 数据来源地的个人信息保护法规；数据供应商许可协议对处理地点和处理方的限制 |
| 外部算力 → Azure | 模型、检查点、训练曲线、验证结果、作业日志 | 回传内容由什么构成；处理过程中有没有混入当地数据 |
| 外部数据 → Azure | 外部采集的实机数据、日志 | 当地数据出境规定 |

平台无法替代法务判断，但可以提供三类**技术控制**，作为合规评估的依据：

1. **按数据级别限定执行位置**：受限数据不离开允许的区域。
2. **在 Azure 侧脱敏**：只有脱敏后的数据可以派发到外部算力。
3. **可追溯的证据链**：每次运行记录输入数据的版本、文件哈希、算力位置；数据版本之间的派生关系记录在 AzureML 中。

![合规感知调度时序图](images/compliance-scheduling.png)

_UML 时序图：红色区域是受限数据派发到外部资源池被拒绝；紫色区域是在 Azure 上脱敏；绿色区域是脱敏数据派发到外部资源池并回传清单。_

## 2. 策略

数据资产（AzureML）上的标签决定它可以在哪些资源池上处理。策略在 `deploy/workflows/files/compliance/policy.json` 中定义：

| `classification` | 允许的资源池 | 说明 |
|---|---|---|
| `restricted` | 仅 Azure 资源池，且资源池所在地必须在数据的 `residency` 列表中 | 含个人信息，或许可协议限定处理地点 |
| `deidentified` | 任意已登记的资源池 | 在 Azure 侧脱敏后的版本，`derived_from` 记录来源版本 |
| `public` | 任意已登记的资源池 | 公开或合成数据：仿真场景集、开源模型 |

资源池也在策略中登记：`provider`（`azure` / `external`）和 `jurisdiction`（所在地）。**默认拒绝**：未分级的数据、未登记的资源池一律拒绝。

策略在两个位置执行：

| 位置 | 做法 |
|---|---|
| 调度前（Azure） | `10-compliance.sh run` 先在 Azure 资源池上运行 `check`，判定不通过就不向目标资源池提交任何作业 |
| 作业内（目标资源池） | 作业在下载数据之前再判定一次，不通过就直接退出（纵深防御：即使绕过提交脚本直接提交，也拿不到数据） |

> 限制：这两处检查都在平台和作业代码里实现，属于软控制。生产环境中，为每个外部资源池配置独立的托管身份（联合凭据分开），在存储层用 RBAC 让外部身份只能读取已脱敏数据所在的容器或路径，策略在身份层面就无法绕过。见 [私有存储的安全设计](private-storage-security.md) 第 5 节。

## 3. 脱敏：全部使用 Azure AI 服务

脱敏作业（`compliance.yaml` `step=deid`）只在 Azure 资源池上运行：Azure AI 服务关闭了公网访问和本地密钥，只能经 VNet 内的私有终结点、以 Workload Identity（`Cognitive Services User` 角色）访问，外部资源池无法调用。

| 数据 | 处理方式 |
|---|---|
| 结构化字段 | 按数据集自带的 `schema.json` 逐列处理：`keep`、`drop`、`hash`（加盐 SHA-256，盐值每次运行随机生成、不保存）、`coarsen_gps`（保留 2 位小数，约 1 km）、`relative_time`（距第一条记录的秒数）、`text_pii` |
| 自由文本列、文本文件 | **Azure AI Language** 个人信息识别（`PiiEntityRecognition`，GA API），识别出的实体被遮盖 |
| 图像 | **Azure AI Face** 人脸检测（`detection_03`，`returnFaceId=false`：只检测、不识别，不需要 Limited Access 申请），对人脸区域做不可逆的模糊 |

规则（`schema.json`）和模型（Language）分工：设备序列号这类业务标识的格式是已知的，由规则按列确定性地处理；自由文本中的人名、电话、邮箱、地址交给模型识别。Language 的自定义正则目前只在容器部署方式下可用，所以没有交给 API。

脱敏结果登记为同一数据资产的新版本：`classification=deidentified`、`derived_from=<源版本>`，并附带 `deid_report.json`，记录每类实体的数量、每张图片的人脸数、各服务的 API 和模型版本、输入输出文件的哈希。报告**只记录数量，不记录值**。

其他数据类型可以用同一套框架接入：视频可以用 Azure AI Video Indexer 的人脸遮盖 API；PDF / Word 文档可以用 Language 的文档 PII（异步作业，存储到存储）；音频转写可以用对话 PII，结果里带音频时间位置。

## 4. 回传清单

在外部资源池上运行的作业（示例中的 `consume` 代表训练或预处理任务）把结果和 `manifest.json` 一起发布到数据湖 `compliance-runs/<run_id>/<资源池>/`：

- 输入：数据资产名称、版本、`classification`、`derived_from`，以及每个文件的 SHA-256
- 执行位置：资源池、`provider`、`jurisdiction`，以及当时的策略判定
- `other_inputs: []`：作业只读取了声明过的数据资产
- 输出文件的 SHA-256、OSMO 工作流 ID、时间

配合 AzureML 中数据版本之间的派生关系，可以回答"这个结果用了哪些数据、在哪里算的、处理过程中有没有引入其他数据"。

## 5. 实测（2026-11-12）

示例数据集 `external-robot-recordings:1`（`10-compliance.sh seed`）：200 条机器人记录，含测试用的操作员姓名和电话、设备序列号、GPS、绝对时间戳、自由文本备注；3 份现场报告；4 张含人脸的图片（微软官方 Face 示例图）。标签：`classification=restricted`、`residency=azure-westus3`。

| 场景 | 工作流 | 结果 |
|---|---|---|
| 受限数据 → 其他云资源池 `ext-sg` | `compliance-check-1` | **拒绝**：受限数据只能在 Azure 资源池上处理。没有向 `ext-sg` 提交任何作业 |
| 绕过提交脚本，直接向 `ext-sg` 提交 | `compliance-consume-5` | 作业内判定**拒绝**，没有下载任何数据，也没有回传任何结果 |
| 受限数据 → Azure 资源池 | `compliance-check-2`、`compliance-consume-1` | 放行并执行 |
| 在 Azure 上脱敏 | `compliance-deid-1` | 约 1 分钟，生成 `external-robot-recordings:2`（`deidentified`）。Language 遮盖了 618 个实体（具体数量取决于生成的测试数据）（人名 406、邮箱 203、电话 3、地址 3、人员称谓 3）；Face 模糊了 7 张人脸；姓名和电话列删除，序列号哈希化，GPS 粗化，时间改为相对时间 |
| 脱敏数据 → `ext-sg` 和 `onprem-h100`（并行） | `compliance-check-3/4`、`compliance-consume-2/3` | 放行；结果和清单发布到 `compliance-runs/` |

另外用公开的图库照片（动作捕捉棚、机器人实验室）验证了人脸检测在机器人数据采集场景中的效果：动捕棚背景中的工作人员和实验室中的工程师均被检出并模糊。

## 6. 安全审计

| 能力 | 状态 |
|---|---|
| Microsoft Defender for Storage | 订阅级已开启（PoC 订阅由策略统一开启），包括上传时恶意软件扫描、敏感数据发现（使用 Microsoft Purview 的敏感信息类型；首次发现最多 24 小时）。可作为“已脱敏数据中不应再出现敏感信息”的第二道检查 |
| Defender for Containers、Defender CSPM | 订阅级已开启 |
| 存储诊断日志 → Log Analytics | 建议开启（PoC 尚未配置）：每次读写可追溯到具体的身份（哪个资源池）、时间和对象 |
| 不可变存储 | 建议对 `compliance-runs/` 等结果目录开启版本控制和不可变策略 |

## 7. Microsoft Purview（规划）

Purview 在本方案中的定位是**数据治理与证据链的中枢**，它不负责脱敏。

| 能力 | 作用 | 注意 |
|---|---|---|
| Data Map 扫描与分类 | 盘点数据湖中的数据集，用内置敏感信息类型自动分类 | 只深入扫描结构化文件（CSV、JSON、Parquet 等，每列采样）；rosbag、视频、点云等二进制数据只采集元数据 |
| 敏感度标签 | 作为数据合规级别的唯一来源，代替本示例中手工设置的 AzureML 标签；Defender for Storage 也继承这些标签 | 与企业现有的 Microsoft Purview Information Protection 标签体系对齐 |
| 端到端血缘 | 通过 Atlas REST API 写入自定义血缘：原始数据 → 脱敏作业 → 脱敏数据 → 训练作业（资源池、所在地）→ 模型 → 回传结果 | Purview 自动采集的血缘只覆盖 ADF / Synapse 等；OSMO 和 AzureML 的血缘由作业调用 API 推送。本示例的清单已按这一结构组织 |
| Unified Catalog | 把采购数据集作为数据产品管理：负责人、使用说明、访问申请审批 | 数据质量规则目前只支持 Delta 表 |
| 私网扫描 | 托管虚拟网络集成运行时 + 托管私有终结点，扫描只走私网的数据湖 | 部署前确认目标区域的可用性 |

不建议使用：存储的数据所有者访问策略（仍为旧版预览）、Purview 数据共享（已退役）；访问控制继续使用 Azure RBAC / ABAC。存储层面的操作审计来自存储诊断日志，不来自 Purview。

## 8. 运行

前提：AzureML 资源（`infra/terraform/azureml.tf`）；脱敏需要 Azure AI 服务（`infra/terraform/ai-services.tf`，`deid_enabled = true`，默认开启）。

```bash
SEED_POOL=onprem-h100 deploy/scripts/10-compliance.sh seed          # 示例数据集 :1（restricted）；SEED_POOL 只用于生成测试数据
deploy/scripts/10-compliance.sh run external-robot-recordings:1 ext-sg       # 拒绝（退出码 3）
deploy/scripts/10-compliance.sh run external-robot-recordings:1 default      # 放行
deploy/scripts/10-compliance.sh deid external-robot-recordings:1             # 生成 :2（deidentified）
deploy/scripts/10-compliance.sh run external-robot-recordings:2 ext-sg       # 放行，结果和清单回传数据湖
```

`AZURE_PLATFORM=t4`：Azure 侧的步骤（check、deid、Azure 资源池上的 consume）改用 AKS 的 GPU 节点，CPU 节点池被验证分片占满时可以并行。生产环境中受限数据所在的区域（`residency`）应与数据来源和合规要求一致，例如靠近数据所在地的 Azure 区域。

| 文件 | 内容 |
|---|---|
| `deploy/workflows/files/compliance/policy.json` | 资源池登记和分级规则 |
| `deploy/workflows/files/compliance/compliance.py` | `seed-sample`、`check`、`deid`、`consume`，以及用于演示材料的 `export-sample`、`blur-url` |
| `deploy/workflows/compliance.yaml` | 工作流（`step=seed|check|deid|consume|export|blur`） |
| `deploy/scripts/10-compliance.sh` | 提交脚本 |
| `infra/terraform/ai-services.tf` | Azure AI Language（`TextAnalytics`，SKU `S`）、Azure AI Face（S0）：私有终结点、关闭公网和本地密钥、`id-osmo` 的 `Cognitive Services User` 角色 |
