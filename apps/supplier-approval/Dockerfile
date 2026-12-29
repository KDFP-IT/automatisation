FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir openpyxl==3.1.5 python-docx==1.2.0 pypdf==6.5.0 reportlab==4.4.7 pypdfium2==5.14.0 Pillow==13.0.0
RUN pip install --no-cache-dir opencv-python-headless==4.12.0.88 numpy==2.2.6
COPY approval-label.png approval-serif.png marks.py requisites.py requisite_model.py app.py approval.py price_zones.py price-zones.json address_lookup.py letterhead-first.png letterhead-continuation.png letter-template.docx ./
RUN mkdir -p /data && chown 10001:10001 /data
USER 10001:10001
EXPOSE 8000
CMD ["python","app.py"]
