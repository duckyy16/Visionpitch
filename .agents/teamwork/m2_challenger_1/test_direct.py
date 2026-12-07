import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import time
import server

# Call directly
for i in range(10):
    resp = server.get_match_center_frames_window(0, 100)
    # resp is a Response object
    body = resp.body.decode("utf-8")
    import json
    d = json.loads(body)
    print(f"Direct call {i+1}: {d['query_time_ms']} ms")
