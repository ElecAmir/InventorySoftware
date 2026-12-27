"""v3.8.11: list images no longer stay blank until reload.

Three proved causes (investigation 2026-12-24, imaged 2000-part DB):
1. Blob-cache eviction (cap 300) revoked the just-loaded image before
   img.src was set when the page held more rows than the cap —
   500/page gave exactly 300 ok / 197 broken, all requests HTTP 200.
2. Retry capped at 3 per part per session, never reset — transient
   failures became permanent placeholders until reload.
3. Server wedge at ~16 concurrent requests: licence middleware did
   synchronous DB work on the event loop and the SQLAlchemy pool
   defaulted to 5+10=15 connections (circular wait).

Fix: evict only off-DOM blobs (on-screen Set built once), show before
evicting, concurrency queue (6 in flight) with in-flight dedup,
unbounded backoff retry loading directly on timer, pool 25+25 with
pool_timeout=10, licence gate DB work via run_in_threadpool.
Behavioural proof is the browser scenario run (500/show-all scroll,
fail-then-heal, burst 20/40); these tests pin the contract in source
and the live engine/middleware wiring.
"""
import inspect
import pathlib

import main

ROOT = pathlib.Path(__file__).resolve().parent.parent
INDEX = (ROOT / "app" / "frontend" / "index.html").read_text(encoding="utf-8")
MAIN = (ROOT / "app" / "main.py").read_text(encoding="utf-8")


def _section(src, start, end):
    return src[src.index(start):src.index(end)]


def test_evict_never_rotates_and_only_evicts_off_dom():
    evict = _section(INDEX, "function _partImgEvict(){", "let _partImgIO=null;")
    assert "onScreen" in evict and "new Set()" in evict
    assert "_partImgOrder.push(_partImgOrder.shift())" not in evict
    assert "querySelector('img[src=" not in evict


def test_load_shows_before_evicting_and_resets_retry():
    run = _section(INDEX, "async function _partImgRun(job){",
                   "function partImgLoad(img){")
    assert run.index("partImgShowImg(im,url)") < run.index("_partImgEvict();")
    assert "delete _partImgRetry[job.id]" in run


def test_retry_is_unbounded_backoff_with_direct_timer_load():
    run = _section(INDEX, "async function _partImgRun(job){",
                   "function partImgLoad(img){")
    assert "if(n>3)return" not in INDEX
    assert "Math.min(30000,5000*Math.pow(2,Math.min(n-1,3)))" in run
    # timer re-enqueues the job directly, not via re-intersection
    assert "_partImgEnqueue(job)" in run
    assert "partImgReobserve" not in INDEX


def test_concurrency_queue_and_inflight_dedup():
    assert "const PART_IMG_MAX_INFLIGHT=6;" in INDEX
    assert "_partImgInflight<PART_IMG_MAX_INFLIGHT" in INDEX
    load = _section(INDEX, "function partImgLoad(img){",
                    "function partImgShowImg(img,url){")
    assert "const existing=_partImgJobs[key];" in load
    assert "existing.waiters.push(img)" in load


def test_engine_pool_sized_for_bursts():
    # conftest swaps main.engine for a test engine, so pin the sizing
    # in source (verified live: QueuePool size 25, overflow 25,
    # timeout 10 on a plain import).
    assert ("pool_size=25, max_overflow=25, pool_timeout=10"
            in _section(MAIN, "engine = create_engine(", "SessionLocal"))


def test_licence_gate_runs_off_event_loop():
    src = inspect.getsource(main.license_middleware)
    assert "run_in_threadpool(_gate)" in src
    assert "pool_size=25, max_overflow=25, pool_timeout=10" in MAIN
