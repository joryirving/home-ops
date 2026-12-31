import os
import subprocess
import sys
import time
from pathlib import Path


def available_mib():
    # Kubelet working sets omit much of the Arc's shared memory.
    info = Path('/proc/meminfo').read_text()
    return int(info.split('MemAvailable:')[1].split()[0]) // 1024


if __name__ == '__main__':
    for key, directory in [('PYTHONPATH', '/tmp/libs'), ('LD_LIBRARY_PATH', '/tmp/libs/openvino_genai')]:
        os.environ[key] = os.pathsep.join(filter(None, (directory, os.getenv(key))))
    while available_mib() < 9000:
        print('Waiting for 9000 MiB of available memory on the host')
        time.sleep(30)
    with subprocess.Popen([sys.executable, '-Bu', str(Path(__file__).with_name('serve.py'))]) as child:
        try:
            while child.poll() is None:
                if available_mib() < 3500:
                    print('Stopping VoiceDesign to protect host memory')
                    sys.exit(1)
                time.sleep(0.25)
            sys.exit(child.returncode)
        finally:
            if child.poll() is None:
                child.kill()
