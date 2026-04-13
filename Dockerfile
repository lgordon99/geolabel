FROM python:3.11-slim
WORKDIR /backend
COPY get_batch.py .
RUN chmod +x get_batch.py
