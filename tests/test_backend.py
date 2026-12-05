import pytest

from cameradeck.backend import nearest_choice, parse_number, parse_shutter, pretty_value, step_choice
from cameradeck.simulator import EXPCOMPS, SimulatedCamera, exposure_gain
from cameradeck.backend import CameraError


def test_parse_shutter():
    assert parse_shutter("1/125") == pytest.approx(0.008)
    assert parse_shutter("0.5s") == 0.5
    assert parse_shutter('2"') == 2.0
    assert parse_shutter("30") == 30
    assert parse_shutter("Bulb") is None


def test_parse_number_and_choices():
    assert parse_number("f/5.6") == 5.6
    assert parse_number("+0.7") == 0.7
    assert parse_number("-1,3") == -1.3
    assert parse_number("Auto") is None
    assert nearest_choice(EXPCOMPS, 0.8) == "+0.7"
    assert nearest_choice(EXPCOMPS, -2.0) == "-2.0"
    assert step_choice(["a", "b", "c"], "a", -1) == "a"       # no wrap-around
    assert step_choice(["a", "b", "c"], "b", 1) == "c"
    assert step_choice(["a", "b"], "zzz", 1) == "a"


def test_exposure_gain_follows_stops():
    base = exposure_gain("1/125", "5.6", "400", "0")
    assert base == pytest.approx(1.0)
    assert exposure_gain("1/60", "5.6", "400", "0") == pytest.approx(2 * base, rel=0.05)
    assert exposure_gain("1/125", "8", "400", "0") == pytest.approx(base / 2, rel=0.05)
    assert exposure_gain("1/125", "5.6", "800", "0") == pytest.approx(2 * base)
    assert exposure_gain("1/125", "5.6", "400", "+1.0") == pytest.approx(2 * base)


def test_simulator_settings_and_capture(tmp_path):
    cam = SimulatedCamera(fps=1000)
    with pytest.raises(CameraError):
        cam.get_settings()                                    # not connected yet
    info = cam.connect()
    assert "Z50II" in info.model
    s = cam.get_settings()
    assert s["iso"].value == "400" and "800" in s["iso"].choices
    assert s["program"].readonly and s["battery"].readonly and not s["iso"].readonly
    cam.set_setting("iso", "1600")
    assert cam.get_settings()["iso"].value == "1600"
    with pytest.raises(CameraError):
        cam.set_setting("iso", "123")
    with pytest.raises(CameraError):
        cam.set_setting("program", "A")
    assert cam.preview()[:2] == b"\xff\xd8"
    p = cam.capture(str(tmp_path))
    assert p.endswith(".JPG") and (tmp_path / "DSC_0001.JPG").stat().st_size > 5000
    assert cam.capture(None) is None


def test_overexposed_sim_clips():
    from PySide6.QtGui import QImage
    from cameradeck.liveview import histogram, image_to_rgb
    cam = SimulatedCamera(fps=1000)
    cam.connect()
    cam.set_setting("expcomp", "+3.0")
    img = QImage.fromData(cam.preview())
    _, hi, _ = histogram(image_to_rgb(img, 160))
    cam.set_setting("expcomp", "0")
    _, hi0, _ = histogram(image_to_rgb(QImage.fromData(cam.preview()), 160))
    assert hi > hi0 + 10


def test_pretty_values_from_a_real_z50ii():
    # values as reported by the Z50II through gphoto2 (see README: `cameradeck --diagnose` output)
    assert pretty_value("shutter", "0.0012s") == "1/800"
    assert pretty_value("shutter", "0.0125s") == "1/80"
    assert pretty_value("shutter", "0.5s") == "0.5s"
    assert pretty_value("shutter", "2s") == "2s"
    assert pretty_value("shutter", "1/125") == "1/125"
    assert pretty_value("shutter", "Bulb") == "Bulb"
    assert pretty_value("expcomp", "0.666") == "+0.7"
    assert pretty_value("expcomp", "-1.333") == "-1.3"
    assert pretty_value("expcomp", "0") == "0"
    assert pretty_value("iso", "2000") == "2000"


def test_jpeg_size_reads_the_header():
    from cameradeck.backend import jpeg_size
    cam = SimulatedCamera(fps=1000)
    cam.connect()
    assert jpeg_size(cam.preview()) == (960, 640)
    assert jpeg_size(b"not a jpeg") is None and jpeg_size(b"\xff\xd8\xff\xd9") is None


def test_simulator_touch_focus_moves_the_af_box():
    cam = SimulatedCamera(fps=1000)
    cam.connect()
    cam.focus_at(0.25, 0.75)
    assert cam.af_point == (0.25, 0.75)
    with pytest.raises(CameraError, match="outside"):
        cam.focus_at(1.2, 0.5)
    assert cam.af_point == (0.25, 0.75)
