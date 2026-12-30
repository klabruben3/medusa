FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-afr && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
ENV OCR_LANGUAGES=eng+afr
# Verify both language packs and a real recognition pass before releasing this image.
ENV OMP_THREAD_LIMIT=1
RUN python -c "from PIL import Image, ImageDraw, ImageFont; import pytesseract as o; assert {'eng','afr'} <= set(o.get_languages()); im=Image.new('RGB',(900,110),'white'); ImageDraw.Draw(im).text((20,15),'Module assessment',font=ImageFont.load_default(size=54),fill='black'); assert 'assessment' in o.image_to_string(im,lang='eng+afr',config='--psm 7',timeout=30).lower()"
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-3001}"]
