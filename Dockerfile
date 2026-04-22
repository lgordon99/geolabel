FROM python:3.11-slim
WORKDIR /backend
RUN apt-get update && apt-get install -y expect openssh-client && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir fastapi uvicorn
COPY app.py .
COPY ssh.exp .
RUN chmod +x ssh.exp
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
