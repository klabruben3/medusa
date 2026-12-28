"""Private synthetic F0 pilot. No fallback to a billed provider."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .azure_layout import proposal
from .ocr_ledger import reserve, verify_charge
from ..utils.documents import DocumentError

LIMIT = 4_000_000
BASE = "https://academiq-ocr-pilot-26d7.cognitiveservices.azure.com"
MODEL = "/documentintelligence/documentModels/prebuilt-layout"
URL = BASE + MODEL + ":analyze?api-version=2024-11-30"
TRIAL = json.loads(Path(__file__).with_name("azure_trial.json").read_text())


def configuration(owner):
    ledger = Path(os.getenv("AZURE_OCR_LEDGER", ""))
    if (os.getenv("ACADEMIQ_AZURE_MODE") != "synthetic-f0" or not ledger.is_absolute()
            or not os.getenv("AZURE_OCR_KEY", "").strip()):
        raise DocumentError("Azure pilot disabled.", 503, "disabled")
    if not owner or owner != os.getenv("AZURE_OCR_OWNER"):
        raise DocumentError("Outside approved pilot.", 403, "restricted")
    return "trial", ledger


async def submit(data, transport=None):
    headers = {"Ocp-Apim-Subscription-Key": os.environ["AZURE_OCR_KEY"].strip()}
    async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                                 timeout=30, headers=headers) as client:
        async with client.stream("POST", URL, content=data,
                                 headers={"Content-Type": "application/octet-stream"}) as ack:
            if ack.status_code != 202:
                raise ValueError("Rejected request")
            url = ack.headers["Operation-Location"]
        parts = urlsplit(url)
        if (not url.startswith(BASE + MODEL + "/analyzeResults/") or parts.fragment
                or not parts.path.rsplit("/", 1)[-1] or ".." in parts.path):
            raise ValueError("Unexpected operation URL")
        for _ in range(18):
            await asyncio.sleep(6)
            async with client.stream("GET", url) as reply:
                if reply.status_code != 200:
                    raise ValueError("Polling failed")
                body = bytearray()
                async for chunk in reply.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > 4_000_000:
                        raise ValueError("Oversized response")
                result = json.loads(body)
                if result["status"] == "succeeded":
                    return result
                if result["status"] not in ("running", "notStarted"):
                    raise ValueError("Analysis failed")
        raise TimeoutError()


async def extract(target, content, transport=None):
    _, ledger = configuration(target.owner)
    digest = hashlib.sha256(content).hexdigest()
    if digest not in TRIAL or not 0 < len(content) <= LIMIT:
        raise DocumentError("Approved synthetic files only.", 403, "restricted")
    name, pages = TRIAL[digest]
    if pages not in (1, 2):
        raise DocumentError("Page limit.", 422, "page_limit")
    await asyncio.to_thread(reserve, ledger, "azure-f0", 40, digest, pages)
    try:
        result = await asyncio.wait_for(submit(content, transport), 115)
        value = await asyncio.to_thread(proposal, target, "Azure Layout / " + name, pages, result)
        await asyncio.to_thread(verify_charge, ledger, "azure-f0", digest)
        return value
    except (TimeoutError, httpx.TimeoutException):
        raise DocumentError("Azure timeout.", 504, "timeout") from None
    except (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError, OverflowError):
        raise DocumentError("Azure result unavailable.", 502, "invalid_ocr") from None
