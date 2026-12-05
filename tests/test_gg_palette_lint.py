"""Tests for the VDP palette/sprite lint.

The lint exists because no ROM in this repository is ever executed by CI, so
these two failures compile and analyse clean while displaying an empty,
wrongly-coloured screen. A lint nobody tests is worth little, so the cases
below cover both findings, the shape that must NOT fire, and the rule that a
waiver cannot hide the non-negotiable one.
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINT = ROOT / "tools" / "lint_gg_palette_usage.py"

GOOD = """
void main(void){
    DISPLAY_OFF;
    SPRITES_8x8;
    HIDE_SPRITES;
    set_bkg_palette(0u,1u,k_bg);
    set_sprite_palette(0u,1u,k_spr);
    SHOW_SPRITES;
    DISPLAY_ON;
}
"""

NO_SHOW = """
void main(void){
    SPRITES_8x8;
    HIDE_SPRITES;
    set_bkg_palette(0u,1u,k_bg);
    DISPLAY_ON;
}
"""

CLOBBER = """
void main(void){
    set_bkg_palette(0u,2u,k_bg);
    set_sprite_palette(0u,1u,k_spr);
    SHOW_SPRITES;
}
"""

COMMENTED = """
/* set_sprite_palette(0u,1u,k_spr); discussed but not done */
void main(void){
    set_bkg_palette(0u,2u,k_bg);
    SHOW_SPRITES;
}
"""


def run(*paths):
    p = subprocess.run([sys.executable, str(LINT), *map(str, paths)],
                       capture_output=True, text=True, cwd=ROOT)
    return p.returncode, p.stdout


def write(tmp_path, name, text):
    f = tmp_path / name
    f.write_text(text)
    return f


def test_clean_file_passes(tmp_path):
    code, out = run(write(tmp_path, "ok.c", GOOD))
    assert code == 0, out
    assert "problems=0" in out


def test_sprites_never_enabled_is_caught(tmp_path):
    code, out = run(write(tmp_path, "bad.c", NO_SHOW))
    assert code == 1, out
    assert "never SHOW_SPRITES" in out


def test_sprite_palette_clobbers_background_palette_one(tmp_path):
    code, out = run(write(tmp_path, "bad.c", CLOBBER))
    assert code == 1, out
    assert "overwrites it" in out


def test_single_palette_background_load_is_not_a_conflict(tmp_path):
    # set_bkg_palette(0,1,...) touches only palette 0, so handing palette 1 to
    # sprites is exactly right and must not be reported.
    code, out = run(write(tmp_path, "ok.c", GOOD))
    assert code == 0, out


def test_commented_out_call_does_not_count(tmp_path):
    code, out = run(write(tmp_path, "ok.c", COMMENTED))
    assert code == 0, out


def test_repository_sources_are_clean():
    # The two known palette-1 conflicts are waived with reasons; anything else
    # is a regression.
    code, out = run()
    assert code == 0, out
    assert "problems=0" in out


def test_waivers_only_cover_the_palette_conflict():
    waivers = json.loads((ROOT / "tools" / "gg_palette_lint_waivers.json")
                         .read_text())
    # A waiver is a design decision deferred on the palette conflict. The
    # sprite-enable failure has no trade-off to weigh, so there is deliberately
    # no mechanism to waive it, and the lint must keep it that way.
    assert set(waivers) <= {"_comment", "palette1_conflict"}
    for path, reason in waivers["palette1_conflict"].items():
        assert (ROOT / path).exists(), path
        assert len(reason) > 80, (path, reason)


def test_waiver_cannot_suppress_missing_show_sprites(tmp_path):
    f = write(tmp_path, "main_hero_sprite_lod_room_gg.c", NO_SHOW)
    code, out = run(f)
    assert code == 1, out
    assert "never SHOW_SPRITES" in out
