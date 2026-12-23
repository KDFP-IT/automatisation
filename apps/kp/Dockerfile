FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir openpyxl==3.1.5 pypdfium2==5.14.0 Pillow==13.0.0 opencv-python-headless==4.12.0.88
COPY app.py openwebui.py sample.pdf ./
EXPOSE 8000
RUN mkdir -p /approval-data && chown 10001:10001 /approval-data
USER 10001:10001
CMD ["python", "app.py"]
