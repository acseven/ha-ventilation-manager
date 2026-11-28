"""Privacy guard (R18): no personal or local data in git-tracked text files.

The patterns live in scripts/privacy_scan.py (CI uses them on commits and PR text too).
This file is scanned as well: each sample is built from two fragments, so no sample is a hit
in the source text.
"""

from __future__ import annotations

import subprocess
import time
from datetime import datetime
from pathlib import Path

import pytest

from scripts import privacy_scan
from scripts.privacy_scan import (
    ROOT,
    commit_diffs,
    commit_messages,
    find,
    scan_files,
    tracked,
)


@pytest.mark.parametrize(
    ("head", "tail", "name"),
    [
        ("host 192.168", ".1.20 ok", "ipv4"),
        ("addr fe80:", ":1c2:3d4", "ipv6"),
        ("addr 2001:db8:85a3:0:0:8a2e:", "370:7334", "ipv6"),
        ("mail someone@", "example.org", "email"),
        ("mail a@", "2x.png.example.org", "email"),
        ("at 12.3456, ", "-65.4321", "latlon"),
        ("latitude: 12", ".34567", "lat_or_lon"),
        ('"lon": -65', ".4321", "lat_or_lon"),
        ("token eyJhbGciOiJIUzI1.eyJpc3MiOiJhYmNk", ".c2lnbmF0dXJlX3g", "jwt"),
        ("token eyJhbGciOiJIUzI1.eyJpc3Mi\n  OiJhYmNk.c2lnbm", "F0dXJlX3g", "jwt"),
        ("token gh", "p_abcdefghij0123456789ABCD", "github_token"),
        ("-----BEGIN OPENSSH PRIVATE", " KEY-----", "private_key"),
        ("api_key", "=s3cr3tvalue", "secret"),
        ('password: "', 'hunter22"', "secret"),
        ("access_token", "=abc12345", "secret"),
        ("in /Users", "/someone/x", "local_path"),
        ("see ~", "/notes.txt", "local_path"),
        ("ha at homeassistant", ".local", "hostname"),
        ("ha at server", ".lan", "hostname"),
        ("ha at abcdef.ui.nabu", ".casa", "hostname"),
        ("ha at myha", ".duckdns.org", "hostname"),
        ("ha at ha.tail1234", ".ts.net", "hostname"),
        ("ha at ha:", "8123/lovelace", "hostname"),
        ("unit climate", ".my_real_unit", "ha_id"),
        ("cmds remote", ".my_real_remote", "ha_id"),
        ("rh sensor", ".my_bathroom_humidity", "ha_id"),
        ("peak binary_sensor", ".my_wc_peak", "ha_id"),
        ("out weather", ".my_town", "ha_id"),
        ("fan fan", ".my_real_fan", "ha_id"),
        ("use input_boolean", ".my_helper", "ha_id"),
        ("use notify", ".mobile_" + "app_pixel_9", "ha_id"),
        ("use person", ".someone", "ha_id"),
        ("fan 32:", "123456", "ramses_addr"),
        ("to 29:", "000002", "ramses_addr"),
        ("device 0123456789abcdef", "0123456789abcdef", "device_id"),
        ("host is 10.0.0", ".7.", "ipv4"),
        ("addr fd:", ":1 here", "ipv6"),
        ("addr fe80:", ":1", "ipv6"),
        ("addr 2001:db8:", ":8a2e:370:7334", "ipv6"),
        ("ha at ha.home.ar", "pa", "hostname"),
        ("ha at nas.locald", "omain", "hostname"),
        ("ha at myha.no-", "ip.org", "hostname"),
        ("ha at nas.synology", ".me", "hostname"),
        ("ha at x.myfritz", ".net", "hostname"),
        ("see https:", "//myha.example.net/x", "url_host"),
        ("see http:", "//ha-server:80/x", "url_host"),
        ("at 12.3456 ", "-65.4321", "latlon"),
        ("at 12.34 N, ", "65.43 W", "latlon_deg"),
        ("lat=12", ".34", "lat_or_lon"),
        ("shade cover", ".my_window", "ha_id"),
        ("run automation", ".my_shower", "ha_id"),
        ("run script", ".my_script", "ha_id"),
        ("door lock", ".my_front_door", "ha_id"),
        ("tv media_player", ".my_tv", "ha_id"),
        ("water water_heater", ".my_boiler", "ha_id"),
    ],
)
def test_pattern_catches(head: str, tail: str, name: str) -> None:
    """Each pattern finds its kind of data."""
    assert name in {n for n, _, _ in find(head + tail)}


@pytest.mark.parametrize(
    "text",
    [
        "commit 47e73d9a1b2c3d4e5f60718293a4b5c6d7e8f901",
        "version 2026.11.1 and 1.2.3.4.5",
        "Co-Authored-By: Claude <noreply@anthropic.com>",
        "time 2026-10-24T22:45:00.000000Z, quiet 22:00-07:00, 12:34:56, slice s[1::2]",
        "fan_mode speed 2, medium; Δ 1.8 g/m³ > 0.7 at 14.0 °C",
        "unit climate.vent_unit_1, remote.vent_unit_1, sensor.wc_rh, weather.home_a",
        "action climate.set_fan_mode and remote.send_command; fan.turn_on",
        "files sensor.py, fan.py and binary_sensor.py; climate.attributes, fan.state",
        "from homeassistant.core import HomeAssistant; homeassistant.components.sensor",
        "docs at contributors.home-assistant.io",
        "password: str, api_key=${API_KEY}, password: <your password>, api_key: '***'",
        "f(token=token, secret=self.secret, password=password)",
        "store ventilation_manager.<entry_id>, ULID 01JDXK7Q3ZB8W5",
        "mode climate.HVACMode.AUTO, sensor.async_setup_entry, fan.FanEntity",
        "files select.yaml, sensor.json, light.md",
        "code self.local, config.home, threading.local(), cls.internal",
        "calls time.monotonic(), event.data, date.today(), text.count(x)",
        "pins pkg@1.0, ruff@0.8.4, actions/checkout@v7",
        "floats (0.7, 2.0), 55.0, 19.0, 12.5 13.25, 1.25, -3.5, 123.4567, 200.1234",
        "links https://github.com/x, https://contributors.home-assistant.io/docs, "
        "https://docs.astral.sh/uv, https://claude.com/claude-code",
    ],
)
def test_pattern_ignores(text: str) -> None:
    """Placeholders, code, SHAs, versions, times and synthetic ids are not hits."""
    assert find(text) == []


@pytest.mark.parametrize("word", ["a", "a.", "a-", "1", "1:", "A", "a@", "1.", "-"])
def test_long_word_scans_fast(word: str) -> None:
    """No backtracking blow-up (ReDoS): a 20000-char word scans in under 0.1 s."""
    text = word * (20000 // len(word))
    start = time.perf_counter()
    find(text)
    assert time.perf_counter() - start < 0.1


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout


def test_commit_messages_range_and_fallback() -> None:
    """The range is base..head; an unknown or zero base scans the full history of head."""
    if _git("rev-parse", "--is-shallow-repository").strip() == "true":
        pytest.skip("shallow clone: the history is incomplete")
    head = _git("rev-list", "--no-merges", "-1", "HEAD").strip()
    parents = _git("rev-list", "--parents", "-1", head).split()[1:]
    parent = parents[0] if parents else "0" * 40  # a root commit has no parent
    assert commit_messages(parent, head) == _git("log", "--format=%B", "-1", head)
    full = _git("log", "--format=%B", head)
    assert commit_messages("0" * 40, head) == full
    assert commit_messages("", head) == full
    assert commit_messages("f" * 40, head) == full  # old head gone (force-push)
    with pytest.raises(subprocess.CalledProcessError):
        commit_messages(parent, "f" * 40)  # an unknown head is an error, not an empty scan


def test_tracked_files_are_clean() -> None:
    """No hits in any git-tracked text file, this one and the pattern module included."""
    files = {p.name for p in tracked()}
    assert {"test_privacy.py", "privacy_scan.py"} <= files  # no self-skip
    # Place and pattern name only: the matched text never goes into the output.
    assert [(path, name, line) for path, name, _, line in scan_files()] == []


def test_history_is_clean() -> None:
    """No hit in the added lines of any commit of HEAD (REVIEWED_COMMITS aside)."""
    if _git("rev-parse", "--is-shallow-repository").strip() == "true":
        pytest.skip("shallow clone: the history is incomplete")
    assert [(place, name) for place, name, _, _ in commit_diffs("", "HEAD")] == []


def test_diff_scan_catches_a_removed_value(tmp_path: Path, monkeypatch) -> None:
    """A value added in one commit and removed in the next is still a hit."""

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@" + "t.invalid", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    (tmp_path / "a.txt").write_text("host 10.1.2" + ".3\n")
    git("add", "a.txt")
    git("commit", "-q", "-m", "add")
    (tmp_path / "a.txt").write_text("clean\n")
    git("commit", "-q", "-am", "remove")
    monkeypatch.setattr(privacy_scan, "ROOT", tmp_path)
    hits = commit_diffs("", "HEAD")
    assert [(place.split(":")[1], name) for place, name, _, _ in hits] == [("a.txt", "ipv4")]


def test_history_fixtures_are_synthetic() -> None:
    """Fixture rows sit on whole minutes; a real HA export has seconds and microseconds."""
    times = [
        (p.name, datetime.fromisoformat(line.split(",", 1)[0]))
        for p in sorted((Path(__file__).parent / "fixtures" / "history").glob("*.csv"))
        for line in p.read_text().splitlines()[1:]
    ]
    assert times
    assert [(n, t) for n, t in times if t.second or t.microsecond] == []
