"""Optional CPU recognition of individual header lines. Never fetch model files."""
import hashlib
import os
from functools import lru_cache
from pathlib import Path

SHA256 = "c3461add59bb4323ecba96a492ab75e06dda42467c9e3d0c18db5d1d21924be8"


@lru_cache(maxsize=1)
def open_model(path):
    import onnxruntime as ort
    file = Path(path)
    if file.stat().st_size > 30_000_000:
        raise ValueError("Unexpected OCR model size")
    data = file.read_bytes()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("Unverified OCR model")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    model = ort.InferenceSession(data, options, providers=["CPUExecutionProvider"])
    return model, [""] + model.get_modelmeta().custom_metadata_map["character"].splitlines() + [" "]


def spans(values, gap):
    import numpy as np
    on = np.flatnonzero(values)
    if on.size:
        for group in np.split(on, np.flatnonzero(np.diff(on)>gap)+1):
            yield int(group[0]), int(group[-1])+1


def lines(image):
    from PIL import Image
    import numpy as np
    w,h=image.size
    # Only the heading, first form rows and footer are eligible.
    for y0,y1,coloured in ((0,.26,False),(0,.32,True),(.91,1,False)):
        band=image.crop((0,int(y0*h),w,int(y1*h))).convert("RGB")
        band.thumbnail((1900,900))
        if coloured:
            rgb=np.asarray(band)
            mask=(rgb.max(axis=2)-rgb.min(axis=2))>46
            band=Image.fromarray((~mask).astype("uint8")*255).convert("RGB")
        else:
            mask=np.asarray(band.convert("L"))<147
        mask[:,mask.mean(axis=0)>.74]=False
        mask[mask.mean(axis=1)>.48,:]=False
        used=0
        for a,b in spans(mask.sum(axis=1)>=3,3):
            if not 10<=b-a<=115:
                continue
            for l,r in spans(mask[a:b].sum(axis=0)>0,max(20,int(1.2*(b-a)))):
                if r-l < (b-a)*1.2 or r-l > (b-a)*39:
                    continue
                pad=max(2,(b-a)//9)
                yield band.crop((max(0,l-pad),max(0,a-pad),min(r+pad,band.width),min(b+pad,band.height)))
                used+=1
                if used >= (3 if y0 else 10):
                    break
            if used >= (3 if y0 else 10):
                break


def wide_lines(image):
    """For short handwritten headings, preserve the gap before the number."""
    import numpy as np
    w,h=image.size
    for width in (720,1080):
        gray=image.convert("L").resize((width,round(width*h/w)))
        mask=np.asarray(gray)[:round(width*.24)]<98
        rows=spans(mask.sum(axis=1)>width*.009,4)
        for j,(a,b) in enumerate(rows):
            if j>=2:
                break
            if b-a>=9:
                yield gray.crop((0,max(0,a-4),width,b+4)).convert("RGB")
                break


def read_lines(image, *, wide=False):
    path=os.environ.get("MEDUSA_INK_MODEL")
    if not path:
        return []
    import numpy as np
    model,chars=open_model(path)
    answers=[]
    for line in (wide_lines(image) if wide else lines(image)):
        width=max(16,round(48*line.width/line.height))
        rgb=np.asarray(line.resize((width,48)),dtype=np.float32)
        data=np.zeros((1,3,48,max(320,width)),dtype=np.float32)
        data[0,:,:,:width]=rgb[:,:,::-1].transpose(2,0,1)/127.5-1
        pred=model.run(None,{model.get_inputs()[0].name:data})[0][0]
        ids=pred.argmax(-1)
        keep=(ids!=0)&(ids!=np.r_[-1,ids[:-1]])
        if keep.any() and pred.max(-1)[keep].mean()>=.78:
            answers.append("".join(chars[k] for k in ids[keep]))
    return answers
