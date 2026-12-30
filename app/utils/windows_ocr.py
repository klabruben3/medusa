"""Offline Windows OCR. Only called within the bounded document worker."""
import asyncio


def recognize(image):
    from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode
    from winrt.windows.media.ocr import OcrEngine

    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise RuntimeError("No OCR language installed")
    limit = min(3200, OcrEngine.max_image_dimension)
    raster = image.convert("RGB")
    raster.thumbnail((limit, limit))
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        raster.convert("RGBA").tobytes("raw", "BGRA"), BitmapPixelFormat.BGRA8,
        *raster.size, BitmapAlphaMode.PREMULTIPLIED)

    async def scan():
        result = await asyncio.wait_for(engine.recognize_async(bitmap), timeout=25)
        return "\n".join(line.text for line in result.lines)

    try:
        return asyncio.run(scan())
    finally:
        bitmap.close()
