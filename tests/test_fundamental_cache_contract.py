"""
Deterministic unit tests for FundamentalEngine cache contract (FIX-01).

Validates:
1. Missing cache file returns a valid neutral dict.
2. Empty cache file returns a valid neutral dict.
3. Malformed/corrupted JSON returns a valid neutral dict.
4. Non-dict JSON (e.g. array, integer) returns a valid neutral dict.
5. Valid persisted cache returns actual content.
6. Cache contract guarantees isinstance(get_cached(), dict) and isinstance(last_snapshot, dict).
7. Missing/uninitialized cache is clearly marked (is_cached=False, updated_at=None).
8. Fundamental information remains permanently OBSERVE-only and never authorizes trades.
"""
from pathlib import Path
import json
import pytest

from fundamental.engine import FundamentalEngine, apply_to_decision


def test_missing_cache_file_returns_safe_neutral_dict(tmp_path: Path):
    cache_path = tmp_path / "non_existent_cache.json"
    engine = FundamentalEngine(cache_file=cache_path, db_path=tmp_path / "journal.db", read_only=True)
    
    assert not cache_path.exists()
    snap = engine.last_snapshot
    cached = engine.get_cached()
    
    assert isinstance(snap, dict)
    assert isinstance(cached, dict)
    assert snap["signal"] == "HOLD"
    assert snap["score"] == 0.0
    assert snap["confidence"] == 0.0
    assert snap["is_cached"] is False
    assert snap["updated_at"] is None


def test_empty_cache_file_returns_safe_neutral_dict(tmp_path: Path):
    cache_path = tmp_path / "empty_cache.json"
    cache_path.write_text("   \n  ", encoding="utf-8")
    
    engine = FundamentalEngine(cache_file=cache_path, db_path=tmp_path / "journal.db", read_only=True)
    snap = engine.last_snapshot
    
    assert isinstance(snap, dict)
    assert snap["signal"] == "HOLD"
    assert snap["score"] == 0.0
    assert snap["is_cached"] is False


def test_corrupted_json_cache_returns_safe_neutral_dict(tmp_path: Path):
    cache_path = tmp_path / "corrupted_cache.json"
    cache_path.write_text("{ incomplete json: 1234, broken ...", encoding="utf-8")
    
    engine = FundamentalEngine(cache_file=cache_path, db_path=tmp_path / "journal.db", read_only=True)
    snap = engine.last_snapshot
    
    assert isinstance(snap, dict)
    assert snap["signal"] == "HOLD"
    assert snap["score"] == 0.0
    assert snap["is_cached"] is False


def test_non_dict_json_cache_returns_safe_neutral_dict(tmp_path: Path):
    cache_path = tmp_path / "array_cache.json"
    cache_path.write_text('["not", "a", "dictionary"]', encoding="utf-8")
    
    engine = FundamentalEngine(cache_file=cache_path, db_path=tmp_path / "journal.db", read_only=True)
    snap = engine.last_snapshot
    
    assert isinstance(snap, dict)
    assert snap["signal"] == "HOLD"
    assert snap["is_cached"] is False


def test_valid_cache_loads_and_preserves_content(tmp_path: Path):
    cache_path = tmp_path / "valid_cache.json"
    sample = {
        "updated_at": "2026-11-27T10:00:00Z",
        "signal": "BUY",
        "score": 42.5,
        "confidence": 75.0,
        "sources": ["FRED", "GDELT"],
    }
    cache_path.write_text(json.dumps(sample), encoding="utf-8")
    
    engine = FundamentalEngine(cache_file=cache_path, db_path=tmp_path / "journal.db", read_only=True)
    snap = engine.last_snapshot
    
    assert isinstance(snap, dict)
    assert snap["signal"] == "BUY"
    assert snap["score"] == 42.5
    assert snap["confidence"] == 75.0
    assert snap["is_cached"] is True
    assert snap["updated_at"] == "2026-11-27T10:00:00Z"


def test_fundamental_observe_only_never_authorizes_or_alters_decisions(tmp_path: Path):
    engine = FundamentalEngine(cache_file=tmp_path / "dummy.json", db_path=tmp_path / "journal.db", read_only=True)
    snap = engine.get_cached()
    
    # 1. Technical decision is HOLD
    tech_decision = {"signal": "HOLD", "confidence": 0.0, "reason": "No technical confirmation"}
    out = apply_to_decision(tech_decision, snap)
    assert out["signal"] == "HOLD"
    assert out["fundamental_mode"] == "OBSERVE"
    assert out["fundamental_signal"] == "HOLD"
    
    # 2. Bullish fundamental observation cannot force or alter technical HOLD
    bullish_snap = {"signal": "BUY", "confidence": 99.0, "score": 90.0}
    out2 = apply_to_decision(tech_decision, bullish_snap)
    assert out2["signal"] == "HOLD"
    assert out2["confidence"] == 0.0
    assert out2["fundamental_signal"] == "BUY"
    
    # 3. Mode other than OBSERVE raises ValueError immediately
    with pytest.raises(ValueError, match="Prohibited fundamental decision mode"):
        apply_to_decision(tech_decision, snap, mode="GATE")
