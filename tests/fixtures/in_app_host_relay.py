"""Disposable checker that only exchanges public challenges with a fixture process."""
import json
import os
from pathlib import Path
import subprocess
import sys

source, issuer = sys.argv[1:]
sys.path.insert(0, source)
from gargli import in_app_relay, inputs


def exchange(challenge):
    response = subprocess.run([sys.executable, "-I", "-B", issuer, source],
                              input=json.dumps(challenge), text=True, capture_output=True,
                              check=True, timeout=10)
    return json.loads(response.stdout)


request = inputs.load(Path(os.environ["GARGLI_DESIGN_STATE_REQUEST"]))
print(json.dumps(in_app_relay.collect(request, exchange)))
