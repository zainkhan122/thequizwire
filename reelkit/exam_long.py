#!/usr/bin/env python3
"""Exam long-form renderer: light full-screen MCQ, calm pace, timer, reveal, one-line explanation.
No map/stickers/music. Soft short SFX only. Frank decision 2026-12-25: ~20s/question max.
Usage: python3 reelkit/exam_long.py longform/exam-site-4q.json out.mp4
"""
import json, math, os, subprocess, sys, textwrap, wave
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

W,H=1920,1080; BG=(250,248,242); INK=(24,32,48); MUTED=(90,100,115); ACCENT=(13,110,90); CARD=(255,255,255); LINE=(215,220,228); GOOD=(22,163,74); GOODBG=(220,252,231)
FONT="/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"; BOLD="/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
def font(size,bold=False):
    for p in ([BOLD] if bold else [FONT]):
        if os.path.exists(p): return ImageFont.truetype(p,size)
    return ImageFont.load_default()
def wrap(draw,text,f,maxw):
    words=text.split(); lines=[]; cur=""
    for w in words:
        t=(cur+" "+w).strip()
        if draw.textlength(t,font=f)<=maxw: cur=t
        else: lines.append(cur); cur=w
    if cur: lines.append(cur)
    return lines
def slide(q,idx,total,phase,timer=None):
    im=Image.new("RGB",(W,H),BG); d=ImageDraw.Draw(im)
    d.rectangle([0,0,W,14],fill=ACCENT)
    d.text((90,54),f"Question {idx} of {total}",font=font(34,True),fill=ACCENT)
    try:
        logo=Image.open(Path(__file__).parent.parent/"brand"/"logo.png").convert("RGBA")
        logo.thumbnail((64,64)); tw=d.textlength("TheQuizWire",font=font(36,True)); im.paste(logo,(int(W-90-tw-76),36),logo); d.text((W-90,54),"TheQuizWire",font=font(36,True),fill=INK,anchor="ra")
    except Exception:
        d.text((W-90,54),"TheQuizWire",font=font(34,True),fill=MUTED,anchor="ra")
    # progress
    d.rounded_rectangle([90,112,W-90,126],7,fill=LINE); d.rounded_rectangle([90,112,90+(W-180)*idx/total,126],7,fill=ACCENT)
    y=170; qf=font(58,True)
    for line in wrap(d,q["question"],qf,W-220):
        d.text((110,y),line,font=qf,fill=INK); y+=76
    y+=36; letters="ABCD"
    for i,opt in enumerate(q["options"]):
        correct = phase=="reveal" and i==q["correct"]
        dim = phase=="reveal" and i!=q["correct"]
        box=[110,y,W-110,y+104]
        d.rounded_rectangle(box,20,fill=GOODBG if correct else CARD,outline=GOOD if correct else LINE,width=5 if correct else 2)
        d.ellipse([140,y+22,200,y+82],fill=GOOD if correct else ACCENT)
        d.text((170,y+52),letters[i],font=font(34,True),fill=(255,255,255),anchor="mm")
        d.text((230,y+52),opt,font=font(44,dim==False),fill=MUTED if dim else INK,anchor="lm")
        if correct: d.text((W-150,y+52),"✓",font=font(54,True),fill=GOOD,anchor="mm")
        y+=126
    if phase=="timer" and timer is not None:
        d.text((W//2,H-72),str(timer),font=font(64,True),fill=ACCENT,anchor="mm")
        frac=timer/5; d.rounded_rectangle([W//2-300,H-34,W//2+300,H-20],7,fill=LINE)
        d.rounded_rectangle([W//2-300,H-34,W//2-300+600*frac,H-20],7,fill=ACCENT)
    if phase=="reveal":
        d.text((110,H-78),q["explanation"],font=font(38),fill=INK,anchor="lm")
    return im
def outro(total):
    im=Image.new("RGB",(W,H),BG); d=ImageDraw.Draw(im); d.rectangle([0,0,W,14],fill=ACCENT)
    d.text((W//2,380),f"How many did you get out of {total}?",font=font(72,True),fill=INK,anchor="ma")
    d.text((W//2,520),"Drop your score in the comments",font=font(44),fill=MUTED,anchor="ma")
    try:
        logo=Image.open(Path(__file__).parent.parent/"brand"/"logo.png").convert("RGBA")
        logo.thumbnail((360,80)); im.paste(logo,((W-logo.width)//2,620),logo)
    except Exception:
        d.text((W//2,640),"TheQuizWire  ·  thequizwire.com",font=font(38,True),fill=ACCENT,anchor="ma")
    return im
def tts(text,path,speed=1.08):  # Farhan: voice was too low/slow, increase a little
    try:
        from kokoro_onnx import Kokoro
        import soundfile as sf
        home=os.path.expanduser("~/.cache/kokoro")
        k=Kokoro(f"{home}/kokoro-v1.0.int8.onnx",f"{home}/voices-v1.0.bin")
        pcm,sr=k.create(text,voice="am_michael",speed=speed,lang="en-us")
        sf.write(path,pcm,sr); return True
    except Exception as e:
        print("TTS unavailable, silent timing:",e); return False
def dur(path):
    r=subprocess.run(["ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",str(path)],capture_output=True,text=True)
    return float(r.stdout.strip() or 0)
def main():
    spec=json.load(open(sys.argv[1])); out=Path(sys.argv[2]); work=Path("/tmp/exam-long"); work.mkdir(exist_ok=True)
    segs=[]
    for idx,q in enumerate(spec["questions"],1):
        read_text=f"Question {idx}. {q['question']}"  # options on screen only: calm pace, shorter
        reveal_text=f"The correct answer is {'ABCD'[q['correct']]}. {q['options'][q['correct']]}."  # explanation on screen only, not read aloud
        for phase,text,extra in [("read",read_text,0.1),("reveal",reveal_text,1.6)]:  # reveal hold to read explanation
            wav=work/f"q{idx}-{phase}.wav"; ok=tts(text,wav)
            d=dur(wav) if ok else max(4.0,len(text.split())/2.1)
            img=work/f"q{idx}-{phase}.png"; slide(q,idx,len(spec["questions"]),phase).save(img)
            segs.append((img,d+extra,wav if ok else None))
            if phase=="read":
                for t in range(5,0,-1):  # Farhan: 5s answer time
                    img=work/f"q{idx}-timer{t}.png"; slide(q,idx,len(spec["questions"]),"timer",t).save(img)
                    segs.append((img,1.0,None))
    img=work/"outro.png"; outro(len(spec["questions"])).save(img); segs.append((img,3.0,None))
    # build video + audio
    concat=work/"concat.txt"; audio_parts=[]; t=0
    with open(concat,"w") as f:
        for img,d,wav in segs:
            f.write(f"file '{img}'\nduration {d:.2f}\n")
            if wav: audio_parts.append((t,wav))
            t+=d
        f.write(f"file '{segs[-1][0]}'\n")
    silent=work/"silent.mp4"
    subprocess.run(["ffmpeg","-y","-v","error","-f","concat","-safe","0","-i",str(concat),"-vf","fps=30,format=yuv420p","-c:v","libx264","-preset","medium","-crf","20",str(silent)],check=True)
    total=t
    if audio_parts:
        inputs=[]; filters=[]
        for i,(start,wav) in enumerate(audio_parts):
            inputs+=["-i",str(wav)]; filters.append(f"[{i+1}:a]adelay={int(start*1000)}|{int(start*1000)}[a{i}]")
        mix="".join(f"[a{i}]" for i in range(len(audio_parts)))+f"amix=inputs={len(audio_parts)}:normalize=0[aout]"
        subprocess.run(["ffmpeg","-y","-v","error","-i",str(silent)]+inputs+["-filter_complex",";".join(filters+[mix]),"-map","0:v","-map","[aout]","-c:v","copy","-c:a","aac","-t",str(total),str(out)],check=True)
    else:
        subprocess.run(["ffmpeg","-y","-v","error","-i",str(silent),"-f","lavfi","-i","anullsrc=r=48000:cl=stereo","-shortest","-c:v","copy","-c:a","aac",str(out)],check=True)
    print(f"{out} total={total:.1f}s per-question={total/len(spec['questions']):.1f}s")
if __name__=="__main__": main()
