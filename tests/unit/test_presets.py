import pytest

from vrestore.cli import DeinterlaceChoice, DenoiseLevel, cli_overrides, parse_time
from vrestore.config import DeinterlaceMode, DenoiseMethod, Strength, VideoCodec
from vrestore.errors import ConfigError
from vrestore.presets import (
    build_config,
    deep_merge,
    find_preset,
    list_presets,
    parse_set_option,
)

BUILTIN = {"default", "vhs", "hi8", "minidv", "film_super8"}


def test_all_builtin_presets_exist_and_validate():
    assert BUILTIN <= set(list_presets())
    for name in BUILTIN:
        config = build_config(name, user_config=None)
        assert config.description


def test_vhs_preset_values():
    config = build_config("vhs", user_config=None)
    assert config.deinterlace.mode is DeinterlaceMode.SEND_FIELD
    assert config.denoise.enabled and config.denoise.strength is Strength.MEDIUM


def test_film_preset_uses_nlmeans():
    assert build_config("film_super8", user_config=None).denoise.method is DenoiseMethod.NLMEANS


def test_unknown_preset_lists_available():
    with pytest.raises(ConfigError, match="Available presets"):
        find_preset("betamax")


def test_preset_from_yaml_path(tmp_path):
    custom = tmp_path / "mine.yaml"
    custom.write_text("denoise:\n  enabled: true\n  strength: strong\n", encoding="utf-8")
    assert build_config(str(custom), user_config=None).denoise.strength is Strength.STRONG


def test_unknown_key_is_rejected_with_location(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("denoise:\n  strenght: strong\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"denoise\.strenght"):
        build_config(str(bad), user_config=None)


def test_invalid_value_is_rejected():
    with pytest.raises(ConfigError, match="denoise.strength"):
        build_config("vhs", [{"denoise": {"strength": "extreme"}}], user_config=None)


def test_user_config_file_applies_after_preset(tmp_path):
    user = tmp_path / "config.yaml"
    user.write_text("tools:\n  ffmpeg: C:/ffmpeg/bin\n", encoding="utf-8")
    config = build_config("vhs", user_config=user)
    assert config.tools.ffmpeg is not None and config.tools.ffmpeg.name == "bin"


def test_deep_merge_keeps_siblings():
    merged = deep_merge({"denoise": {"enabled": True, "strength": "light"}}, {"denoise": {"strength": "strong"}})
    assert merged == {"denoise": {"enabled": True, "strength": "strong"}}


def test_set_option_parses_yaml_values():
    assert parse_set_option("denoise.params.luma_tmp=4") == {"denoise": {"params": {"luma_tmp": 4}}}
    assert parse_set_option("deinterlace.force=true") == {"deinterlace": {"force": True}}
    with pytest.raises(ConfigError):
        parse_set_option("denoise.strength")


def test_cli_flags_override_preset():
    overrides = cli_overrides(
        denoise=DenoiseLevel.STRONG,
        deinterlace=DeinterlaceChoice.ON,
        single_rate=True,
        codec=VideoCodec.H265,
        crf=20,
        no_audio=True,
    )
    config = build_config("vhs", [overrides], user_config=None)
    assert config.denoise.strength is Strength.STRONG
    assert config.deinterlace.force is True
    assert config.deinterlace.mode is DeinterlaceMode.SEND_FRAME
    assert config.encode.codec is VideoCodec.H265 and config.encode.crf == 20
    assert config.audio.keep is False


def test_cli_denoise_off_and_unset_flags_change_nothing():
    assert cli_overrides() == {}
    config = build_config("vhs", [cli_overrides(denoise=DenoiseLevel.OFF)], user_config=None)
    assert config.denoise.enabled is False
    assert config.denoise.strength is Strength.MEDIUM  # preset value untouched


def test_set_beats_cli_flags():
    config = build_config(
        "vhs",
        [cli_overrides(denoise=DenoiseLevel.LIGHT), parse_set_option("denoise.strength=strong")],
        user_config=None,
    )
    assert config.denoise.strength is Strength.STRONG


@pytest.mark.parametrize(("text", "seconds"), [("90", 90), ("1:30", 90), ("01:02:03.5", 3723.5), ("2.25", 2.25)])
def test_parse_time(text, seconds):
    assert parse_time(text) == seconds


def test_parse_time_rejects_garbage():
    with pytest.raises(ConfigError):
        parse_time("1m30s")
