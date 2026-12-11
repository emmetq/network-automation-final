# Build from the repository root, so the image can read the Ansible inventory:
#   docker build -f config-pipeline/Dockerfile -t config-pipeline .
FROM python:3.14-slim
WORKDIR /app
COPY config-pipeline/requirements.txt config-pipeline/
RUN pip install --no-cache-dir -r config-pipeline/requirements.txt
COPY inventory/ inventory/
COPY config-pipeline/generate.py config-pipeline/template.j2 config-pipeline/
CMD ["python", "config-pipeline/generate.py"]
