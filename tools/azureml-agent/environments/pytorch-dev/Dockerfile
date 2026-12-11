# PyTorch dev image for Azure ML dev containers and jobs. Interactive jobs (JupyterLab, VS Code, SSH)
# need sshd in the image: Azure ML starts the services through an internal SSH server.
#   amlx env build pytorch-dev tools/azureml-agent/environments/pytorch-dev
FROM nvcr.io/nvidia/pytorch:25.10-py3
RUN apt-get update && apt-get install -y --no-install-recommends openssh-server \
    && rm -rf /var/lib/apt/lists/* && mkdir -p /run/sshd
RUN pip install --no-cache-dir jupyterlab tensorboard "mlflow-skinny>=3" azureml-mlflow
