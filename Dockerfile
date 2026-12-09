FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends libexpat1 git && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir fastapi lightning rasterio requests timm uvicorn huggingface_hub scipy matplotlib setuptools wheel torch
RUN pip install --no-cache-dir --no-build-isolation git+https://github.com/facebookresearch/sam2.git
WORKDIR /backend
COPY backend_app.py dataset.py datamodule.py model.py request_check.py /backend/
EXPOSE 8000
CMD ["uvicorn", "backend_app:app", "--host", "0.0.0.0", "--port", "8000"]
