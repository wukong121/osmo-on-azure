# osmo-on-azure

English | [简体中文](README.zh-CN.md)

GPU compute platforms on Azure for embodied-AI and robotics teams. The repo contains two independent solutions that can be adopted separately or together:

| Solution | When to use | Documents |
|---|---|---|
| **A. Simulation job scheduling with OSMO** ([NVIDIA OSMO](https://github.com/NVIDIA/OSMO) on AKS) | Batch simulation, training and sim2sim validation pipelines across simulators (Isaac / MuJoCo / Gazebo), scheduled across Azure, other clouds and on-prem | below, [docs/hybrid-robot-pipeline.md](docs/hybrid-robot-pipeline.md) |
| **B. Azure ML GPU development platform** (existing GPU VMs as AKS flex nodes) | Whole GPU VMs (e.g. 8× H100) become Azure ML compute: dev containers, training, experiment tracking, model registry — driven by coding agents through CLI / MCP / Skill | [PoC report](docs/azureml-gpu-poc-report.md), [docs/aks-flex-node.md](docs/aks-flex-node.md) |

## Solution A architecture: simulation job scheduling with OSMO (PoC phase 1)

![OSMO on Azure architecture](docs/images/azure-architecture.png)

_Edges: green = private (VNet / Private Link) · orange dashed = public entry (AKS API: admin IPs only; HTTPS ingress via Traefik: internet, OSMO/Keycloak authentication) · grey = outbound via NAT · blue dotted = identity / monitoring._

## Solution B architecture: Azure ML GPU development platform (existing GPU VMs)

![Azure ML GPU development platform architecture](docs/images/azureml-gpu-dev-architecture.png)

_Existing GPU VMs (any subscription in the tenant, any region) join a dedicated AKS cluster as flex nodes (AKS public preview) — no k3s, no Azure Arc; the Azure ML extension on that AKS attaches it to the workspace as Kubernetes compute. Pod networking runs over VNet peering (Unbounded-Net), and jobs reach the workspace storage, data lake and ACR through private endpoints with a managed identity — no keys are handed out. Developers and coding agents use the platform through `amlx` (CLI + MCP + Skill). Edges: green = private · green dashed = pod network · orange dashed = SSH over WebSocket · blue dotted = identity / DNS._

## Documents

| Document | Contents |
|---|---|
| [docs/reference-repos.md](docs/reference-repos.md) (Chinese) | Review of the reference repos (NVIDIA/OSMO, microsoft/physical-ai-toolchain): version choice, PostgreSQL TLS, reusable parts |
| [docs/operations-guide.md](docs/operations-guide.md) (Chinese) | Operations guide: resume the environment, log in, view workflow history and logs, check resources, cost control, troubleshooting |
| [docs/azureml-loop.md](docs/azureml-loop.md) (Chinese) | OSMO + AzureML closed loop: data lake → Isaac Lab training on T4 → MLflow tracking and model registry → sim2sim validation in MuJoCo and Gazebo |
| [docs/hybrid-robot-pipeline.md](docs/hybrid-robot-pipeline.md) (Chinese) | Hybrid robot training and sim2sim pipeline: one OSMO control plane in Azure schedules AKS, another cloud and on-prem GPU; training on-prem, validation in MuJoCo and Gazebo (vendor ROS 2 stack) across pools, results and gating in AzureML |
| [docs/compliance-aware-scheduling.md](docs/compliance-aware-scheduling.md) (Chinese) | Compliance-aware scheduling: a data asset's classification decides which pools may process it; restricted data stays in Azure and is de-identified there with Azure AI Language and Azure AI Face before it may go to other pools; returned results carry a traceable manifest; Microsoft Purview as the to-be governance hub |
| [docs/azureml-gpu-poc-report.md](docs/azureml-gpu-poc-report.md) (Chinese) | Solution B PoC report: existing GPU VMs as Azure ML compute through AKS flex nodes — deployment, GPU dev containers (JupyterLab / VS Code / SSH), custom images, training with live metrics, distributed training, failure diagnosis, model registry, all driven by coding agents through the `amlx` CLI, MCP server and Agent Skill ([tools/azureml-agent](tools/azureml-agent/README.md)); demo script: [docs/azureml-gpu-dev-demo.md](docs/azureml-gpu-dev-demo.md) |
| [docs/aks-flex-node.md](docs/aks-flex-node.md) (Chinese) | How existing GPU VMs (any subscription / region) join AKS as flex nodes (preview) and become Azure ML compute: networking (Unbounded-Net, VNet peering, private DNS), GPU Operator, Azure ML extension, instance types, caveats; verified on T4 and dual-H100 VMs |
| [docs/scheduler-options.md](docs/scheduler-options.md) (Chinese) | GPU training scheduler options: Azure ML (Volcano) vs. OSMO + KAI with Azure ML as the system of record vs. CycleCloud Workspace for Slurm; recommended architecture on one AKS, trial plan |
| [docs/private-storage-security.md](docs/private-storage-security.md) (Chinese) | Private storage design for multi-cloud + on-prem jobs: storage gateway, federated identity, no keys, mapped to security best practices |
| [docs/t4-feasibility.md](docs/t4-feasibility.md) (Chinese) | Feasibility of running Isaac Lab / Isaac Sim / MuJoCo / Gazebo on T4 GPUs |
| [docs/images/](docs/images/) | Solution A Azure architecture (with external compute), solution B Azure ML GPU development platform architecture, OSMO + AzureML closed-loop sequence, hybrid training and validation sequence, compliance-aware scheduling sequence, OSMO deployment architecture, OSMO workflow sequence |
| [infra/terraform/](infra/terraform/README.md) | Azure infrastructure: AKS (system, CPU and T4 Spot GPU pools), private data services, static ingress IP, AzureML workspace and robotics data lake |
| [deploy/](deploy/README.md) | OSMO 6.3.1 deployment (GPU Operator, KAI, OSMO service, backend operator, Traefik, Keycloak), acceptance checks and simulation samples |

## Current status (PoC phase 1)

- **Platform**: NVIDIA OSMO 6.3.1 (open source; `service` and `backend-operator` charts 1.3.1) on AKS in West US 3, provisioned with Terraform.
- **Compute**:
  - System pool for platform components.
  - Dedicated CPU pool `npcpu` for OSMO CPU tasks.
  - NVIDIA T4 Spot pool `npgput4` (driver 595 via the GPU Operator) for GPU tasks.
  - Tasks are scheduled by KAI.
- **Networking**:
  - The AKS API is public and accepts admin IPs only.
  - PostgreSQL, Redis, Blob storage and Key Vault are reached over private networking only.
  - OSMO is published at a public HTTPS hostname through Traefik, using your own certificate and a static IP.
- **Authentication**:
  - Web UI: Keycloak (official Operator). Users sign in with username and password, and OSMO roles (`osmo-admin` / `osmo-user`) come from Keycloak groups.
  - CLI and automation: OSMO access tokens.
- **Validated**:
  - Main path: login → submit → queue → schedule → status → logs → artifacts.
  - Simulation samples:
    - Isaac Lab 3.0 headless training on T4
    - MuJoCo on the CPU pool
    - Gazebo Harmonic on the CPU pool
- **AzureML closed loop** ([docs/azureml-loop.md](docs/azureml-loop.md)):
  - OSMO runs the work; AzureML is the system of record for experiments (MLflow), models and data assets.
  - One OSMO workflow trains a policy with Isaac Lab on T4, registers it in AzureML, validates it in MuJoCo and Gazebo (sim2sim), and a success-rate gate tags the model version as passed or failed.
  - Data comes from a private ADLS Gen2 data lake registered as an AzureML data asset. All access uses Workload Identity.
- **Hybrid compute: other clouds and on-prem, results in Azure** ([docs/hybrid-robot-pipeline.md](docs/hybrid-robot-pipeline.md), [docs/private-storage-security.md](docs/private-storage-security.md)):
  - External Kubernetes clusters (simulated: k3s in another region and network; k3s on an H100 server) join OSMO as pools. They only make outbound HTTPS connections: no inbound ports, no VPN or peering.
  - Storage stays private-only. External jobs reach it through an SNI-passthrough storage gateway on the public entry (TLS end to end, egress-IP allow-list) and authenticate with the OSMO managed identity through workload identity federation, with no keys.
  - Pipeline: Isaac Lab training on the on-prem H100 → AzureML model registry → sim2sim shards spread over three pools → results in the Azure data lake → gate and promotion in AzureML.
  - Long training runs use OSMO task checkpoints: the training folder is uploaded to Blob every 10 minutes, and an evicted or preempted task is rescheduled automatically and resumes from the latest checkpoint (about 50 s from eviction to training again in the PoC).
- **Compliance-aware scheduling** ([docs/compliance-aware-scheduling.md](docs/compliance-aware-scheduling.md)):
  - Data asset tags (`restricted` / `deidentified` / `public`) decide which pools may process the data; checks run before dispatch (in Azure) and again inside the job, fail closed.
  - De-identification runs on Azure with Azure AI Language (PII detection) and Azure AI Face (face detection only), reached through private endpoints with Workload Identity; the result is a new data asset version linked to its source.
- **Legged robot sim2sim at scale** ([docs/hybrid-robot-pipeline.md](docs/hybrid-robot-pipeline.md)):
  - Replaces manual, joystick-driven sim2sim checks: two pretrained point-foot biped policies run through 1000–1200 MuJoCo scenarios (velocity commands × friction × payload × push × latency) in 10 parallel OSMO tasks.
  - A second simulator runs the vendor's own ROS 2 deployment stack (Gazebo Classic + ros2_control + C++ RL controller) on a scenario subset, from an image built in the cluster and stored in a private ACR; a model must pass in both simulators.
  - A gate on fall rate and velocity tracking decides which version becomes `stage=production` (champion/challenger), and a new scenario-set version re-validates every registered model.
- **Agent-friendly Azure ML on existing GPU VMs** ([PoC report](docs/azureml-gpu-poc-report.md), [docs/aks-flex-node.md](docs/aks-flex-node.md)):
  - Existing GPU VMs join a dedicated AKS as flex nodes (preview, no k3s or Arc) and the Azure ML extension on AKS attaches them as Kubernetes compute — verified on a dual-H100 VM in another subscription and region, including 2-GPU distributed training over NVLink.
  - The GPU VMs' VNet is peered with the workspace's private endpoints; Terraform (`aml_compute_enabled`) and `deploy/scripts/11-azureml-compute.sh` set it up.
  - `amlx` (CLI + MCP server + Agent Skill) lets Codex, Cursor, GitHub Copilot or Claude Code open GPU dev containers, submit training, read live metrics and logs, register models and build custom images.
- **Known limitations**: see [deploy/README.md](deploy/README.md#known-limitations-phase-1). For example, the workflow-data SAS workaround stays in place until OSMO 6.4, and the subscription shuts the environment down every night.
