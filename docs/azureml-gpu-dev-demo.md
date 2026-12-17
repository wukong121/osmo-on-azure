# 演示脚本：用 coding agent 在 Azure ML GPU 上开发与训练

> 面向算法 / 研发团队，约 25 分钟。主线是“用自然语言让 agent 完成平台操作”，每一步同时展示 Azure ML Studio 中的对应结果，说明 agent 操作的都是标准的 Azure ML 对象。部署与技术细节见 [PoC 验证报告](azureml-gpu-poc-report.md) 和 [aks-flex-node.md](aks-flex-node.md)。

## 1. 会前准备（提前一天）

| 项 | 操作 | 检查 |
|---|---|---|
| GPU 计算在线 | `amlx status` | `flex-h100` 为 Succeeded，实例类型有 `gpu-1`、`gpu-2`，无残留作业 |
| 镜像已缓存 | 提前各跑一次 `isaaclab-dev`、`pytorch-dev` 的作业或开发容器 | 首次拉取 Isaac Lab 镜像约 8 分钟，缓存后开发容器约 2 分钟就绪 |
| Agent 已接入 | 安装 skill（`~/.agents/skills/azureml-gpu`）和 MCP（见 `tools/azureml-agent/README.md`） | 在 agent 里问“列出 azureml 的工具”能看到 `aml_*` |
| 训练参数 | 准备好训练仓库地址和任务 ID（环境变量 `TRAIN_REPO`、`TRAIN_TASK`），演示用 300 次迭代 | 预先跑通一次，记下作业名备用 |
| SSH | 演示机能 SSH 到跳板机（工作区网络中、已 `az login` 的主机；如启用 JIT 先申请）；跳板机的 Azure CLI 已装 `websockets`；`amlx` 配置的 `ssh_public_key` 包含演示机公钥 | 预先开一个开发容器，`ssh aml-<作业>` 连通并确认主机指纹 |
| 浏览器 | 登录 Azure ML Studio，打开工作区的 Jobs、Models、Environments 页 | — |
| 失败样例 | 预先提交一个参数错误的作业（例如错误的任务 ID），用于“排查失败”环节 | 作业状态 Failed |

## 2. 演示流程

### 第 1 幕：看清算力（2 分钟）

对 agent 说：

> 现在 Azure ML 上有哪些 GPU 可用？有没有正在跑的任务？

预期：agent 调用 `aml_status`，回答计算 `flex-h100`、实例类型（`gpu-1` = 1 张 H100、`gpu-2` = 2 张 H100）、当前活动作业。

讲解要点：已有的 GPU 虚拟机以 AKS flex node 加入 AKS，成为 Azure ML 的计算；研发看到的是“计算 + 实例类型”，不需要关心机器在哪里。

### 第 2 幕：GPU 开发容器（6 分钟）

> 用 isaaclab-dev 环境给我开一个 GPU 开发容器，把当前目录作为代码，挂载数据集 pointfoot-sim2sim-scenarios，2 小时后自动停止。

预期：agent 调用 `aml_dev_start(environment="isaaclab-dev", code_dir=".", data={"scenes": "pointfoot-sim2sim-scenarios"}, hours=2)`，约 2 分钟后返回作业名和连接方式。

接着说：

> 给我这个开发容器的 SSH 配置（经跳板机），并在里面启动 JupyterLab。

预期：agent 调用 `aml_dev_ssh_config(name, jump=...)` 返回 `~/.ssh/config` 条目，写入后调用 `aml_dev_jupyter`，返回 `http://localhost:8888/lab`。

现场展示：

1. 终端里 `ssh aml-<作业>` 连进去，`nvidia-smi`、`ls ~/work ~/work/inputs/scenes`；
2. VS Code：Remote-SSH: Connect to Host → `aml-<作业>`，打开 `/home/azureuser/work`；
3. VS Code 自动转发 8888 端口（或 `ssh -N -L 8888:127.0.0.1:8888 aml-<作业>`），浏览器打开 `http://localhost:8888/lab`，选择 **Isaac Lab (Isaac Sim Python)** 内核，运行 `!nvidia-smi`。

讲解要点：这就是“开发容器”，但它是 Azure ML 的交互式作业：自动停止、按身份授权（只有作业所有者能访问）、记录在 Studio 中（Jobs → `dev-containers`）。连接走 SSH，不依赖浏览器登录，研发习惯的 VS Code 远程开发方式不变。

### 第 3 幕：提交训练（6 分钟）

> 用 examples/legged-train/job.yml 提交训练，迭代 300 次，告诉我作业名。

预期：agent 调用 `aml_submit_job(yaml_file=..., overrides={"environment_variables.MAX_ITERATIONS": "300", ...})`，返回作业名和 Studio 链接。

接着问：

> 训练进展怎么样？奖励在上升吗？

预期：agent 调用 `aml_job_metrics(history=True)` 和 `aml_job_logs`，总结当前迭代、平均奖励的趋势。同时在 Studio 的作业页面展示实时曲线（训练期间每 30 秒更新）。

讲解要点：MLflow 在每个作业中预先配置，训练脚本不需要任何 Azure 相关代码；TensorBoard 风格的训练器通过 `tb2mlflow.py` 同步曲线。

### 第 4 幕：排查失败（3 分钟）

> 我之前那个失败的训练是怎么回事？

预期：agent 调用 `aml_list_jobs` 找到失败作业，再调用 `aml_job_status` 和 `aml_job_logs`，引用关键错误行并给出修改建议。

讲解要点：排查不需要登录机器、不需要翻 UI，日志和错误都能通过工具直接拿到。

### 第 5 幕：登记模型（3 分钟）

> 训练完成后，把 outputs/model 登记为模型 legged-policy-dev，标注迭代次数。

预期：agent 调用 `aml_register_model`。在 Studio 的 Models 页展示新版本，点进去看到来源作业（血缘）、标签和 ONNX 文件。

### 第 6 幕：自定义镜像（2 分钟，口述 + 展示结果）

> 我需要在 isaaclab-dev 的基础上加装一个 Python 包，帮我做成新环境。

预期：agent 写一个 `FROM .../isaaclab-dev` 的 Dockerfile，调用 `aml_build_environment(builder="cluster")`。现场不等待构建完成（约 10 分钟），展示 Environments 页中已有的 `pytorch-dev`、`isaaclab-dev`。

### 收尾（3 分钟）

- 同样的操作都有一行 CLI：`amlx status`、`amlx dev start`、`amlx run -f job.yml`、`amlx job metrics`、`amlx model register`。
- 所有对象（作业、开发容器、指标、模型、环境、数据资产）都在 Azure ML 中，团队成员、CI、Studio 看到的是同一份。
- 收尾时让 agent 停止开发容器：“把我的开发容器关掉。”（`aml_cancel_job`）

## 3. 备用方案

| 情况 | 处理 |
|---|---|
| Agent 调用工具出错或卡住 | 切换到 CLI（`amlx ...`）完成同一步骤，输出与 MCP 相同 |
| 开发容器启动超过 5 分钟 | 检查 `amlx status` 中是否有作业占用 GPU；用会前准备好的开发容器继续 |
| 训练提交后等待时间过长 | 展示会前跑完的作业（曲线、日志、模型登记） |
| 网络无法访问 Studio | 用 `amlx job metrics --history`、`amlx job logs` 展示同样的信息 |
