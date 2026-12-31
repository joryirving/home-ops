import io
import json
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import openvino_genai as genai

from supervise import available_mib

INSTRUCTION = (
    'A grown woman around forty, speaking conversational American English in a low, lightly husky alto. '
    'Quiet confidence and dry wit. A velvety, rounded chest resonance, with a tender warmth beneath the '
    'textured tone. A tiny catch of laughter, clear words, relaxed pace and downward endings. She teases '
    'a close friend with a raised eyebrow and an affectionate smile, then slides easily back to business.'
)
generation = threading.Lock()


def synthesize(text):
    result = pipeline.generate(text, None, instruct=INSTRUCTION, language='English', rng_seed=711, max_new_tokens=245)
    samples = np.asarray(result.speeches[0].data).reshape(-1)
    if not samples.size or not np.isfinite(samples).all() or np.max(np.abs(samples)) < 0.01:
        raise ValueError('Invalid waveform')
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wav:
        wav.setparams((1, 2, int(result.output_sample_rate), 0, 'NONE', 'NONE'))
        wav.writeframes((np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes())
    return buf.getvalue()


class Speech(BaseHTTPRequestHandler):
    timeout = 5

    def log_request(self, code='-', size='-'):
        if code != 200:
            print('Request status:', code)

    def do_GET(self):
        if self.path != '/readyz':
            return self.send_error(404)
        self.send_response(200 if available_mib() >= 4000 else 503)
        self.end_headers()

    def do_POST(self):
        if self.path != '/v1/audio/speech':
            return self.send_error(404)
        if self.headers.get_content_type() != 'application/json':
            return self.send_error(415)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 4096:
                return self.send_error(413)
            data = json.loads(self.rfile.read(length))
        except (ValueError, RecursionError):
            return self.send_error(400)
        if not isinstance(data, dict) or not isinstance(data.get('input'), str):
            return self.send_error(400)
        text = data['input'].strip()
        if not text or len(text) > 160 or not text.isprintable():
            return self.send_error(400, 'Send one short line of up to 160 characters')
        if data.get('response_format', 'wav') != 'wav' or data.get('voice', 'miso') != 'miso':
            return self.send_error(400, 'Only the miso voice and WAV format are available')
        if available_mib() < 4000:
            return self.send_error(503)
        if not generation.acquire(blocking=False):
            return self.send_error(429)
        try:
            body = synthesize(text)
        except Exception as exc:
            print('Generation failed:', type(exc).__name__)
            return self.send_error(500)
        finally:
            generation.release()
        self.send_response(200)
        self.send_header('Content-Type', 'audio/wav')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == '__main__':
    pipeline = genai.Text2SpeechPipeline(
        '/tmp/model', 'GPU', DEVICE_PROPERTIES={'GPU': {'COMPILATION_NUM_THREADS': 1}}, PERFORMANCE_HINT='LATENCY'
    )
    synthesize('Hey, you.')
    print('VoiceDesign ready')
    ThreadingHTTPServer(('0.0.0.0', 8000), Speech).serve_forever()
