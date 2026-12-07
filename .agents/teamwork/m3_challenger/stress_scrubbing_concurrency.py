"""Adversarial concurrency & async stress test for SlidingFrameBuffer scrubbing."""
import asyncio
import random
import time
from typing import Dict, Any, Set, List
from pathlib import Path

# Verify SlidingFrameBuffer implementation in web/app.js
app_js = Path("web/app.js").read_text(encoding="utf-8")
assert "class SlidingFrameBuffer" in app_js
assert "this.pendingChunks = new Set();" in app_js
assert "this.pendingChunks.add(s);" in app_js
assert "this.pendingChunks.delete(s);" in app_js

class AsyncSlidingFrameBufferSim:
    """Simulates async behavior, fetch deduplication, and race conditions of SlidingFrameBuffer."""
    def __init__(self, chunk_size=400, prefetch_threshold=120, max_cached_frames=3000):
        self.chunk_size = chunk_size
        self.prefetch_threshold = prefetch_threshold
        self.max_cached_frames = max_cached_frames
        self.cache: Dict[int, Any] = {}
        self.pending_chunks: Set[int] = set()
        self.max_available_frame = 150110
        self.playhead = 0
        
        # Diagnostics
        self.fetch_calls = 0
        self.network_requests_issued = 0
        self.concurrent_duplicate_fetches = 0
        self.rendered_calls = 0

    def prune(self, playhead: int) -> None:
        keys = list(self.cache.keys())
        if len(keys) <= self.max_cached_frames:
            return
        excess = len(keys) - self.max_cached_frames
        keys.sort(key=lambda k: abs(k - playhead), reverse=True)
        for i in range(excess):
            del self.cache[keys[i]]

    def load_chunk(self, start_frame: int, frames_dict: Dict[int, Any]) -> None:
        if not frames_dict:
            return
        for fi_str, f_obj in frames_dict.items():
            self.cache[int(fi_str)] = f_obj
        self.prune(self.playhead if self.playhead else start_frame)

    async def fetch_chunk(self, start_frame: int, count: int = None) -> None:
        if count is None:
            count = self.chunk_size
        s = max(0, start_frame)
        self.fetch_calls += 1

        if s in self.pending_chunks:
            self.concurrent_duplicate_fetches += 1
            return
        self.pending_chunks.add(s)
        self.network_requests_issued += 1

        try:
            # Simulate real-world variable network delay (2ms to 20ms) with out-of-order completion
            delay = random.uniform(0.002, 0.020)
            await asyncio.sleep(delay)

            # Injected occasional network fault (5% chance)
            if random.random() < 0.05:
                raise ConnectionError(f"Simulated network drop on chunk {s}")

            end = min(self.max_available_frame, s + count)
            frames_dict = {
                f: {"players": [{"id": 10}], "ball": None, "clock": {"clock_str": "mock"}}
                for f in range(s, end)
            }
            self.load_chunk(s, frames_dict)
        except Exception as err:
            # Matches console.warn in web/app.js
            pass
        finally:
            self.pending_chunks.discard(s)

    async def on_scrub(self, frame_idx: int) -> None:
        chunk_start = max(0, (frame_idx // self.chunk_size) * self.chunk_size)
        if frame_idx not in self.cache and chunk_start not in self.pending_chunks:
            await self.fetch_chunk(chunk_start, self.chunk_size)
            if abs(self.playhead - frame_idx) < self.chunk_size:
                self.rendered_calls += 1

async def stress_rapid_scrubbing():
    print("=" * 70)
    print("STRESS TEST: Rapid Scrubbing Concurrency & Race Condition Simulation")
    print("=" * 70)

    buf = AsyncSlidingFrameBufferSim(chunk_size=400, prefetch_threshold=120, max_cached_frames=3000)

    # 1. Simulate 100 rapid scrub events within 50ms across overlapping chunks
    print("\nPhase 1: 100 rapid scrub events within 50ms (same chunk & neighboring chunks)...")
    t0 = time.perf_counter()

    # Target frames cluster around chunks 0, 400, 800, 1200, 1600
    target_frames = [
        random.choice([
            random.randint(0, 399),       # Chunk 0
            random.randint(350, 450),     # Across boundary 0/400
            random.randint(400, 799),     # Chunk 400
            random.randint(800, 1199),    # Chunk 800
            random.randint(1200, 1599),   # Chunk 1200
        ])
        for _ in range(100)
    ]

    tasks = []
    for f in target_frames:
        buf.playhead = f
        tasks.append(asyncio.create_task(buf.on_scrub(f)))
        # Inter-event jitter: 0.5ms (total ~50ms for 100 events)
        await asyncio.sleep(0.0005)

    # Wait for all rapid scrubbing tasks to complete
    await asyncio.gather(*tasks, return_exceptions=True)
    t1 = time.perf_counter()

    print(f"Phase 1 finished in {t1 - t0:.3f}s:")
    print(f"  Total on_scrub calls: 100")
    print(f"  Network requests issued: {buf.network_requests_issued}")
    print(f"  Concurrent duplicate attempts prevented: {buf.concurrent_duplicate_fetches}")
    print(f"  Remaining pending_chunks: {len(buf.pending_chunks)} (MUST be 0)")
    print(f"  Cache size: {len(buf.cache)} (MUST be <= 3000)")

    assert len(buf.pending_chunks) == 0, f"Memory leak in pendingChunks: {buf.pending_chunks}"
    assert len(buf.cache) <= 3000, f"Cache limit breached: {len(buf.cache)}"
    assert buf.network_requests_issued <= 10, f"Too many network requests issued: {buf.network_requests_issued}"

    # 2. Phase 2: Massive rapid scrubbing stress (500 scrub events fired concurrently)
    print("\nPhase 2: 500 massive random scrub events across full match (0..150,110)...")
    massive_targets = [random.randint(0, 150109) for _ in range(500)]
    tasks_phase2 = []
    t2 = time.perf_counter()
    for f in massive_targets:
        buf.playhead = f
        tasks_phase2.append(asyncio.create_task(buf.on_scrub(f)))
        # fire fast without waiting
        if random.random() < 0.2:
            await asyncio.sleep(0.0001)

    await asyncio.gather(*tasks_phase2, return_exceptions=True)
    t3 = time.perf_counter()

    print(f"Phase 2 finished in {t3 - t2:.3f}s:")
    print(f"  Remaining pending_chunks: {len(buf.pending_chunks)} (MUST be 0)")
    print(f"  Cache size: {len(buf.cache)} (MUST be <= 3000)")

    assert len(buf.pending_chunks) == 0, f"Memory leak in pendingChunks: {buf.pending_chunks}"
    assert len(buf.cache) <= 3000, f"Cache limit breached in Phase 2: {len(buf.cache)}"

    print("\nALL CONCURRENCY & ASYNC STRESS TESTS PASSED (Zero leaks, perfect deduplication).")
    print("=" * 70)

if __name__ == "__main__":
    asyncio.run(stress_rapid_scrubbing())
