"""Local framing hints using the already bundled OpenCV detector; no identity recognition."""
import json
from pathlib import Path
import statistics
import sys


def detect(path):
    import cv2
    detector=cv2.CascadeClassifier(str(Path(cv2.data.haarcascades)/'haarcascade_frontalface_default.xml'))
    video=cv2.VideoCapture(str(path));count=video.get(cv2.CAP_PROP_FRAME_COUNT);faces=[]
    try:
        for part in (0,.25,.5,.75,.95):
            video.set(cv2.CAP_PROP_POS_FRAMES,int(max(0,count-1)*part));ok,frame=video.read()
            if not ok:continue
            height,width=frame.shape[:2];scale=min(1,720/max(width,height))
            gray=cv2.cvtColor(cv2.resize(frame,(round(width*scale),round(height*scale))),cv2.COLOR_BGR2GRAY)
            boxes=detector.detectMultiScale(gray,scaleFactor=1.1,minNeighbors=5,minSize=(24,24))
            if len(boxes)!=1:continue
            x,y,w,h=map(float,boxes[0]);faces.append({'cx':(x+w/2)/gray.shape[1],'cy':(y+h/2)/gray.shape[0],'h':min(1,h*1.35/gray.shape[0])})
    finally:video.release()
    if len(faces)<3 or any(max(f[k] for f in faces)-min(f[k] for f in faces)>.2 for k in ('cx','cy')):
        return {'ready':False,'samples':len(faces)}
    return {'ready':True,'samples':len(faces),'face':{k:round(statistics.median(f[k] for f in faces),6) for k in ('cx','cy','h')}}


if __name__=='__main__':
    Path(sys.argv[2]).write_text(json.dumps(detect(Path(sys.argv[1]))),encoding='utf-8')
