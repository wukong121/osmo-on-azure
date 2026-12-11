# Isaac Lab dev image for Azure ML dev containers and training jobs:
#  - sshd (Azure ML interactive jobs start JupyterLab / VS Code / SSH through it)
#  - JupyterLab with an "Isaac Lab" kernel (the Isaac Sim Python), MLflow for live metrics
#   amlx env build isaaclab-dev tools/azureml-agent/environments/isaaclab-dev
FROM nvcr.io/nvidia/isaac-lab:2.1.0
ENV ACCEPT_EULA=Y PRIVACY_CONSENT=Y
RUN apt-get update && apt-get install -y --no-install-recommends openssh-server git python3-pip \
    && rm -rf /var/lib/apt/lists/* && mkdir -p /run/sshd
RUN pip3 install --no-cache-dir jupyterlab
RUN /isaac-sim/python.sh -m pip install --no-cache-dir \
      "mlflow-skinny>=3" azureml-mlflow ipykernel toml \
    && /isaac-sim/python.sh -m ipykernel install --prefix /usr/local \
      --name isaaclab --display-name "Isaac Lab (Isaac Sim Python)"
