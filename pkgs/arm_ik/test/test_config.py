from pathlib import Path

import pytest

from arm_ik.config import (
    ConfigError,
    bridge_toml,
    build_arms,
    clear_saved,
    config_from_dict,
    load_config,
    load_saved,
    save_config,
)

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


@pytest.mark.parametrize("name", ["arms.toml", "arms_v6.toml"])
def test_shipped_configs_load(name):
    _, arms = build_arms(load_config(CONFIG_DIR / name))
    assert [a.name for a in arms] == ["left", "right"]
    text = bridge_toml(arms)
    assert text.count("[[Motor]]") == sum(1 for a in arms for m in a.maps if m.motor is not None)


def test_motor_mapping_and_bounds():
    config = load_config(CONFIG_DIR / "arms.toml")
    data = {
        "arms": [
            {
                "name": "left",
                "base_link": "base_link-chest-head",
                "tip_link": "left-wrist-link",
                "joints": [
                    {
                        "name": "left-pec-joint",
                        "motor": 7,
                        "sign": -1,
                        "offset_deg": 10,
                        "limits_deg": [-30, 20],
                    },
                    {"name": "left-elbow-joint", "motor": 9, "motor_joint": "LElbow"},
                ],
            }
        ]
    }
    c = config_from_dict(data, config.urdf_text, "test_master.urdf")
    _, [arm] = build_arms(c)
    # Unmapped joints are held still.
    names = [m.name for m in arm.maps]
    held = [n for n, lo, hi in zip(names, arm.chain.lower, arm.chain.upper) if lo == hi]
    assert held == ["left-shoulder-joint", "left-wrist-joint"]
    q = arm.from_degrees([20, 0, 5, 0])
    assert arm.to_motors(q) == pytest.approx({"left-pec-joint": -10.0, "LElbow": 5.0})
    assert arm.motor_bounds(arm.maps[0]) == (-10, 40)
    assert 'JointName = "LElbow"' in bridge_toml([arm])


def test_bad_configs():
    urdf = load_config(CONFIG_DIR / "arms.toml").urdf_text
    base = {"name": "a", "base_link": "base_link-chest-head", "tip_link": "left-wrist-link"}
    with pytest.raises(ConfigError):
        build_arms(
            config_from_dict(
                {"arms": [{**base, "joints": [{"name": "knee", "motor": 1}]}]}, urdf, "u"
            )
        )
    with pytest.raises(ConfigError):
        build_arms(
            config_from_dict(
                {
                    "arms": [
                        {**base, "joints": [{"name": "left-pec-joint", "motor": 1}]},
                        {**base, "name": "b", "joints": [{"name": "left-pec-joint", "motor": 1}]},
                    ]
                },
                urdf,
                "u",
            )
        )
    with pytest.raises(ConfigError):
        config_from_dict({"arms": [{**base, "joints": [{"name": "x", "motor": 300}]}]}, urdf, "u")
    with pytest.raises(ConfigError):
        config_from_dict({"arms": []}, urdf, "u")


def test_saved_config_round_trip(tmp_path):
    assert load_saved(tmp_path) is None
    config = load_config(CONFIG_DIR / "arms_v6.toml")
    config.arms[0].joints[0].sign = -1.0
    config.arms[0].joints[1].limits_deg = (-20.0, 35.0)
    config.arms[0].joints[2].motor = None
    config.motion.max_speed_deg_s = 30.0
    save_config(config, tmp_path)
    assert load_saved(tmp_path) == config
    # A second save replaces the first, and leaves nothing else behind.
    config.arms.pop()
    save_config(config, tmp_path)
    assert load_saved(tmp_path) == config
    assert [p.name for p in tmp_path.iterdir()] == ["config.json"]
    clear_saved(tmp_path)
    clear_saved(tmp_path)
    assert load_saved(tmp_path) is None


def test_saved_config_problems(tmp_path):
    config = load_config(CONFIG_DIR / "arms.toml")
    # No directory, no save: the caller reports it instead of saving somewhere temporary.
    with pytest.raises(OSError):
        save_config(config, tmp_path / "missing")
    assert load_saved(tmp_path / "missing") is None
    bad = ["{not json", "[]", '{"config": {"arms": []}}', '{"urdf": "<robot/>", "config": 3}']
    for text in bad:
        (tmp_path / "config.json").write_text(text)
        with pytest.raises(ConfigError):
            load_saved(tmp_path)
