FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY devices.yml template.j2 generate.py ./
CMD ["python", "generate.py"]