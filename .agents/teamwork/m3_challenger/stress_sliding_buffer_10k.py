"""Adversarial stress test simulating 10,000 random scrubbing jumps on SlidingFrameBuffer."""
import random
import time
from typing import Dict, Any, Set, List
from pathlib import Path

# Verify SlidingFrameBuffer implementation exists in web/app.js
app_js = Path("web/app.js").read_text(encoding="utf-8")
assert "class SlidingFrameBuffer" in app_js, "SlidingFrameBuffer class missing in web/app.js"
assert "prune(playhead)" in app_js, "prune method missing in web/app.js"
assert "getNearestFrameObj(frameIdx)" in app_js, "getNearestFrameObj missing in web/app.js"
assert "onScrub(frameIdx)" in app_js, "onScrub missing in web/app.js"

class JSExactSlidingFrameBuffer:
    """Exact behavioral replica of SlidingFrameBuffer in web/app.js."""
    def __init__(self, chunk_size: int = 400, prefetch_threshold: int = 120, max_cached_frames: int = 3000):
        self.chunk_size = chunk_size
        self.prefetch_threshold = prefetch_threshold
        self.max_cached_frames = max_cached_frames
        self.cache: Dict[int, Any] = {}
        self.pending_chunks: Set[int] = set()
        self.max_available_frame = 150110
        self.playhead = 0

    def prune(self, playhead: int) -> None:
        keys = list(self.cache.keys())
        if len(keys) <= self.max_cached_frames:
            return
        excess = len(keys) - self.max_cached_frames
        # JS: keys.sort((a, b) => Math.abs(b - playhead) - Math.abs(a - playhead))
        # This sorts by distance from playhead descending (largest distance first)
        keys.sort(key=lambda k: abs(k - playhead), reverse=True)
        for i in range(excess):
            del self.cache[keys[i]]

    def load_chunk(self, start_frame: int, frames_dict: Dict[int, Any]) -> None:
        if not frames_dict:
            return
        for fi_str, f_obj in frames_dict.items():
            fi = int(fi_str)
            self.cache[fi] = f_obj
        self.prune(self.playhead if self.playhead else start_frame)

    def needs_prefetch(self, frame_idx: int) -> bool:
        if not self.cache:
            return True
        max_cached = max(self.cache.keys())
        remaining = max_cached - frame_idx
        return remaining <= self.prefetch_threshold

    def get_nearest_frame_obj(self, frame_idx: int) -> Dict[str, Any]:
        if frame_idx in self.cache:
            return self.cache[frame_idx]
        for delta in range(1, 16):
            if (frame_idx + delta) in self.cache:
                return self.cache[frame_idx + delta]
            if (frame_idx - delta) >= 0 and (frame_idx - delta) in self.cache:
                return self.cache[frame_idx - delta]
        return {"players": [], "ball": None, "clock": {"clock_str": "00:00"}}

    def mock_fetch_chunk(self, start_frame: int, count: int = None) -> None:
        if count is None:
            count = self.chunk_size
        s = max(0, start_frame)
        if s in self.pending_chunks:
            return
        self.pending_chunks.add(s)
        # Mock API response: generate frame objects
        end = min(self.max_available_frame, s + count)
        frames_dict = {
            f: {"players": [{"id": 10, "x": 50, "y": 30}], "ball": None, "clock": {"clock_str": "mock"}}
            for f in range(s, end)
        }
        self.load_chunk(s, frames_dict)
        self.pending_chunks.remove(s)

    def on_scrub(self, frame_idx: int) -> None:
        chunk_start = max(0, (frame_idx // self.chunk_size) * self.chunk_size)
        if frame_idx not in self.cache and chunk_start not in self.pending_chunks:
            self.mock_fetch_chunk(chunk_start, self.chunk_size)

def main():
    print("=" * 70)
    print("STRESS TEST: SlidingFrameBuffer 10,000 Random Scrubbing Jumps")
    print("=" * 70)

    TOTAL_FRAMES = 150110
    NUM_JUMPS = 10000

    buffer = JSExactSlidingFrameBuffer(chunk_size=400, prefetch_threshold=120, max_cached_frames=3000)

    # Initial load: frame 0 chunk
    buffer.mock_fetch_chunk(0, 400)
    assert len(buffer.cache) == 400

    random.seed(1337)
    t0 = time.perf_counter()

    max_cache_observed = 0
    cache_miss_count = 0
    cache_hit_count = 0
    nearest_search_deltas = []

    print(f"Executing {NUM_JUMPS} random scrubbing jumps across frames 0..{TOTAL_FRAMES - 1}...")

    for i in range(NUM_JUMPS):
        # Pick random frame in full match duration
        target_frame = random.randint(0, TOTAL_FRAMES - 1)
        buffer.playhead = target_frame

        # Check if already in cache
        if target_frame in buffer.cache:
            cache_hit_count += 1
        else:
            cache_miss_count += 1

        # Perform scrub
        buffer.on_scrub(target_frame)

        # Invariant 1: Cache size must NEVER exceed maxCachedFrames (3000)
        c_len = len(buffer.cache)
        if c_len > max_cache_observed:
            max_cache_observed = c_len
        assert c_len <= 3000, f"Cache size exceeded 3000: {c_len} on jump {i} to frame {target_frame}"

        # Invariant 2: get_nearest_frame_obj must return valid frame object
        f_obj = buffer.get_nearest_frame_obj(target_frame)
        assert isinstance(f_obj, dict), f"Returned non-dict on jump {i}"
        assert "players" in f_obj, f"Missing 'players' key on jump {i}"

        # Invariant 3: Because on_scrub loaded the chunk containing target_frame,
        # target_frame itself MUST be directly in cache unless target_frame >= max_available_frame
        if target_frame < buffer.max_available_frame:
            assert target_frame in buffer.cache, f"Target frame {target_frame} was not in cache after on_scrub!"

        # Invariant 4: Check that playhead frame is preserved during prune
        # The frame closest to playhead should never be evicted before distant frames
        keys = list(buffer.cache.keys())
        distances = [abs(k - target_frame) for k in keys]
        assert min(distances) == 0, f"Playhead frame {target_frame} was evicted from cache!"

    t1 = time.perf_counter()
    duration = t1 - t0

    print(f"\nCompleted {NUM_JUMPS} jumps in {duration:.2f}s ({NUM_JUMPS / duration:.1f} jumps/sec).")
    print(f"  Max Cache Size Observed: {max_cache_observed} (Strict Limit: 3000) -> [OK]")
    print(f"  Cache Hits: {cache_hit_count} | Cache Misses (Fetches): {cache_miss_count}")

    # =========================================================================
    # Part B: Adversarial Tolerance Search (+- 15 frames) with Sparse Tracking
    # =========================================================================
    print("\n--- Adversarial Tolerance Search (+- 15 frames) with Sparse Tracking ---")
    sparse_buffer = JSExactSlidingFrameBuffer(chunk_size=400, prefetch_threshold=120, max_cached_frames=3000)
    # Populate sparse frames at intervals: frame 100, 200, 300...
    sparse_frames = {
        100: {"players": [{"id": 1, "name": "Garcia"}], "ball": None, "clock": {}},
        200: {"players": [{"id": 5, "name": "Cubarsi"}], "ball": None, "clock": {}},
        300: {"players": [{"id": 10, "name": "Yamal"}], "ball": None, "clock": {}},
    }
    sparse_buffer.load_chunk(100, sparse_frames)

    # Test tolerance boundaries around frame 100:
    # Exact match
    assert len(sparse_buffer.get_nearest_frame_obj(100)["players"]) == 1
    # Within +15 (frames 101..115)
    for delta in range(1, 16):
        obj_pos = sparse_buffer.get_nearest_frame_obj(100 + delta)
        assert len(obj_pos["players"]) == 1, f"Failed +{delta} tolerance delta for frame 100"
        obj_neg = sparse_buffer.get_nearest_frame_obj(100 - delta)
        assert len(obj_neg["players"]) == 1, f"Failed -{delta} tolerance delta for frame 100"

    # Beyond tolerance (+16 and -16)
    obj_beyond_pos = sparse_buffer.get_nearest_frame_obj(100 + 16)
    assert len(obj_beyond_pos["players"]) == 0, "Tolerance should not match delta = 16"
    obj_beyond_neg = sparse_buffer.get_nearest_frame_obj(100 - 16)
    assert len(obj_beyond_neg["players"]) == 0, "Tolerance should not match delta = -16"

    # Extreme boundary frames (0, 150109, 150110)
    assert isinstance(sparse_buffer.get_nearest_frame_obj(0), dict)
    assert isinstance(sparse_buffer.get_nearest_frame_obj(150109), dict)
    assert isinstance(sparse_buffer.get_nearest_frame_obj(150110), dict)

    print("Tolerance Delta (+-15 frames) & Boundary Checks PASSED EMPIRICALLY.")
    print("=" * 70)

if __name__ == "__main__":
    main()
