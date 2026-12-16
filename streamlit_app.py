"""Tamil Voiceover: phone-friendly web app using Sarvam AI.

Needs two secrets in the host's settings (never in this file):
  SARVAM_API_KEY = "..."
  APP_PASSWORD = "..."
"""
import base64
import hmac
import io
import re
import subprocess
import tempfile
import wave
from pathlib import Path

import imageio_ffmpeg
import streamlit as st
from sarvamai import SarvamAI

RATE = 48000
GAP = 0.25  # seconds between sentences
V3, V4 = "bulbul:v3", "bulbul:v4-flash"
# name: (gender, description, model, speaker)
VOICES = {
    "Ishita": ("Female", "Sarvam's pick for Tamil", V3, "ishita"),
    "Ritu": ("Female", "Sarvam's pick for Tamil", V3, "ritu"),
    "Priya": ("Female", "general use", V3, "priya"),
    "Roopa": ("Female", "general use", V3, "roopa"),
    "Pooja": ("Female", "general use", V3, "pooja"),
    "Aravind": ("Male", "Tamil adverts", V4, "aravind_ta_ads"),
    "Vijay": ("Male", "Tamil narration", V4, "vijay_ta_narration"),
    "Gokul": ("Male", "Tamil narration", V4, "gokul_ta_narration"),
    "Thriller": ("Male", "Tamil suspense, by Aravind", V4, "aravind_ta_suspense"),
    "Ratan": ("Male", "Sarvam's pick for Tamil", V3, "ratan"),
    "Rohan": ("Male", "Sarvam's pick for Tamil", V3, "rohan"),
    "Shubh": ("Male", "general use", V3, "shubh"),
}
AUTO = "Let the agent decide"
SAMPLE = "வணக்கம்! புதிய காய்கறிகள், இப்போது உங்கள் வீட்டு வாசலில். இன்றே ஆர்டர் செய்யுங்கள்!"
RULES = """You plan Tamil voiceovers. Reply in exactly this format:
VOICE: one name from the list
REASON: a few words in English
SCRIPT:
the words to speak

Voices:
""" + "\n".join(f"{n}: {v[0]}, {v[1]}" for n, v in VOICES.items()) + """

Voice: if the user names a voice, or asks for a female or male voice, always obey.
Otherwise choose what suits the audience and message.
Script: natural spoken Tamil, Tamil letters only, including brand names.
Write numbers and prices as Tamil words. Short sentences. No emojis.
About 30 seconds (60 words) unless the user says otherwise.
Use only facts the user gave. Never invent prices or offers."""


def get_client():
    return SarvamAI(api_subscription_key=st.secrets["SARVAM_API_KEY"])


def plan(request):
    """Return (voice name, reason, script)."""
    messages = [{"role": "system", "content": RULES},
                {"role": "user", "content": request}]
    for _ in range(3):
        reply = get_client().chat.completions(
            model="sarvam-105b-conversations", messages=messages, max_tokens=3000,
        ).choices[0].message.content or ""
        voice = re.search(rf"VOICE:\W*({'|'.join(VOICES)})\b", reply, re.I)
        reason = re.search(r"REASON:\s*(.+)", reply)
        script = re.search(r"SCRIPT:\W*?\n(.+)", reply, re.S)
        if voice and script:
            return voice[1].capitalize(), reason[1].strip() if reason else "", script[1].strip()
    raise RuntimeError("No usable script came back. Please try again.")


def stamp(t):
    ms = round(t * 1000)
    return f"{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02},{ms%1000:03}"


def split_lines(script):
    out = []
    for line in re.split(r"(?<=[.!?])\s+|\n+", script):
        line = line.strip()
        while len(line) > 2000:  # API limit is 2,500 characters
            cut = line.rfind(" ", 0, 2000)
            cut = cut if cut > 0 else 2000
            out.append(line[:cut])
            line = line[cut:].strip()
        if line:
            out.append(line)
    return out


def speak(text, voice):
    """Return raw 16-bit mono audio for one piece of text."""
    _, _, model, speaker = VOICES[voice]
    r = get_client().text_to_speech.convert(
        text=text, language_code="ta-IN", model=model, speaker=speaker,
        speech_sample_rate=RATE, enable_preprocessing=True)
    with wave.open(io.BytesIO(base64.b64decode(r.audios[0]))) as w:
        return w.readframes(w.getnframes())


@st.cache_data(show_spinner=False)
def sample(voice):
    """Each voice's sample is paid for once, then reused until the app restarts."""
    return to_mp3(speak(SAMPLE, voice))


def record(script, voice, progress):
    """Return (mp3 bytes, srt text)."""
    lines = split_lines(script)
    pcm, srt, clock = [], [], 0.0
    for i, line in enumerate(lines, 1):
        progress.progress((i - 1) / len(lines), f"Recording {i} of {len(lines)}")
        part = speak(line, voice)
        end = clock + len(part) / 2 / RATE
        srt.append(f"{i}\n{stamp(clock)} --> {stamp(end)}\n{line}\n")
        pcm += [part, b"\0\0" * int(GAP * RATE)]
        clock = end + GAP
    progress.progress(1.0, "Finishing")
    return to_mp3(b"".join(pcm)), "\n".join(srt)


def to_mp3(pcm):
    with tempfile.TemporaryDirectory() as tmp:
        raw, mp3 = Path(tmp, "a.raw"), Path(tmp, "a.mp3")
        raw.write_bytes(pcm)
        subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error",
             "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", str(raw),
             "-af", "loudnorm=I=-16:TP=-1.5", "-ar", str(RATE), "-b:a", "192k",
             str(mp3)], check=True)
        return mp3.read_bytes()


def new_plan(request):
    voice, reason, script = plan(request)
    st.session_state.update(picked=voice, reason=reason, script=script)
    st.session_state.pop("result", None)


def label(voice):
    return voice if voice == AUTO else f"{voice}: {VOICES[voice][0].lower()}, {VOICES[voice][1]}"


def choose(voice):
    st.session_state.voice = voice


def attempt(message, work):
    """Run a step and show problems in plain words."""
    try:
        with st.spinner(message):
            work()
        return True
    except Exception as e:
        code = getattr(e, "status_code", None)
        if code in (401, 403):
            st.error("Sarvam rejected the key. Check SARVAM_API_KEY in the app's secrets.")
        elif code in (402, 429):
            st.error("Sarvam says you are out of credit or sending too fast.")
        else:
            st.error(f"That didn't work: {str(e)[:300]}")
        return False


def has_text(value):
    if not value.strip():
        st.warning("Type something first.")
    return bool(value.strip())


def login():
    if st.session_state.get("ok"):
        return
    with st.form("login"):
        typed = st.text_input("Password", type="password")
        if st.form_submit_button("Open", type="primary", width="stretch"):
            if hmac.compare_digest(typed.encode(), st.secrets["APP_PASSWORD"].encode()):
                st.session_state.ok = True
                st.rerun()
            st.error("Wrong password.")
    st.stop()


st.set_page_config(page_title="Tamil Voiceover", page_icon="🎙️")
st.title("Tamil Voiceover")

if not all(st.secrets.get(k) for k in ("SARVAM_API_KEY", "APP_PASSWORD")):
    st.error("Add SARVAM_API_KEY and APP_PASSWORD in the app's Secrets settings.")
    st.stop()
login()

topic = st.text_area(
    "What is the voiceover about?", key="topic",
    placeholder="Ad for Eptomart fresh vegetables, home delivery in Chennai, female voice")
st.selectbox("Voice", [AUTO, *VOICES], format_func=label, key="voice")

with st.expander("Listen to the voices"):
    st.caption("Tap a voice to hear it. Each new sample uses a little Sarvam credit.")
    gender = st.radio("Show", ["Female", "Male"], horizontal=True)
    for name in [n for n, v in VOICES.items() if v[0] == gender]:
        if st.button(f"▶ {name}: {VOICES[name][1]}", key=f"play_{name}", width="stretch"):
            st.session_state.playing = name
        if st.session_state.get("playing") == name:
            clip = []
            if attempt("Loading sample...", lambda n=name: clip.append(sample(n))):
                st.audio(clip[0], format="audio/mpeg")
                st.button(f"Use {name}", key=f"use_{name}", type="primary",
                          width="stretch", on_click=choose, args=(name,))

if st.button("Write script", type="primary", width="stretch") and has_text(topic):
    attempt("Writing...", lambda: new_plan(topic))

if "script" in st.session_state:
    change = st.text_input("Ask for a change", placeholder="Make it shorter")
    if st.button("Rewrite", width="stretch") and has_text(change):
        attempt("Rewriting...", lambda: new_plan(
            f"Original request: {topic}\n\nCurrent voice: {st.session_state.picked}\n"
            f"Current script:\n{st.session_state.script}\n\nChange this: {change}"))

    if st.session_state.voice == AUTO:
        voice = st.session_state.picked
        st.caption(f"The agent chose **{voice}** ({VOICES[voice][0].lower()}): "
                   f"{st.session_state.reason}")
    else:
        voice = st.session_state.voice
        st.caption(f"Using your choice: **{voice}** ({VOICES[voice][0].lower()})")
    st.text_area("Script (you can edit it)", key="script", height=260)

    if st.button("Record", type="primary", width="stretch") and has_text(
            st.session_state.script):
        bar = st.progress(0.0)

        def work():
            st.session_state.result = record(
                st.session_state.script, voice, bar)
        attempt("Recording...", work)
        bar.empty()

if "result" in st.session_state:
    mp3, srt = st.session_state.result
    st.audio(mp3, format="audio/mpeg")
    st.download_button("Save MP3", mp3, "voiceover.mp3", "audio/mpeg", width="stretch")
    st.download_button("Save captions", srt, "captions.srt", "text/plain", width="stretch")
