"""R29 synthetic rendering, alignment and provenance. No model or network needed."""

import base64
import io
import json

import httpx
import pytest
from PIL import Image, ImageDraw

from browserops_agent import trace
from evals.miniwob import vision29 as v


def reply(answer="", target=""):
    return json.dumps(dict(observation="evidence", answer=answer, target=target))


def sample():
    image = Image.new("RGB", (350, 200), "white")
    props = {}
    for i, (k, color) in enumerate(
        [("11", "#fe2828"), ("3", "#ffcccc"), ("5", "blue"), ("7", "black")]
    ):
        x = 20 + i * 50
        image.paste(color, (x, 65, x + 28, 93))
        props[k] = {"bbox": [x, 65, 28, 28]}
    page = "\n".join(f"[{bid}] generic, clickable" for bid in props)
    return {"screenshot": image, "extra_element_properties": props}, page, list(props)


def test_geometry_is_invertible_and_does_not_overpaint_the_controls():
    obs, page, ids = sample()
    original = obs["screenshot"].tobytes()
    image, geo = v.frame(obs, ids, page)
    assert image == v.frame(obs, ids, page)[0]
    assert obs["screenshot"].tobytes() == original
    patch = Image.open(io.BytesIO(image))
    assert geo["image_wh"] == list(patch.size)
    assert geo["crop_xyxy"][0] > 0 and 1 < geo["scale_xy"][0] <= 2.5
    assert set(ids) == set(geo["id_tags"])
    for k, (x, y) in geo["viewport_xy"].items():
        assert [x, y] == [obs["extra_element_properties"][k]["bbox"][0] + 14, 79]
        pt = geo["centres_xy"][k]
        for i, coord in enumerate((x, y)):
            assert pt[i] == round((coord - geo["crop_xyxy"][i]) * geo["scale_xy"][i])
        assert patch.getpixel(tuple(pt)) == tuple(geo["swatches_rgb"][k])
        for lft, top, right, bottom in geo["id_tags"].values():
            assert not (lft <= pt[0] <= right and top <= pt[1] <= bottom)


def test_invalid_or_offscreen_candidates_have_no_visual_authority():
    obs, page, ids = sample()
    props = obs["extra_element_properties"]
    props["11"]["visibility"] = 0
    props["3"]["bbox"] = [-40, -50, 28, 28]
    props["7"]["bbox"] = [float("nan"), 20, 53, 36]
    props["9"] = {"bbox": [40, 38, 25, 25]}
    page += "\n[9] heading 'text'\n[91] button 'inactive', disabled=True"
    props["91"] = props["9"]
    _, geo = v.frame(obs, ids + ["9", "91"], page)
    assert list(geo["centres_xy"]) == ["5"]
    with pytest.raises(ValueError, match="unbound"):
        v.ground("Click the swatch", page, geo, reply(target="11"))
    geo["swatches_rgb"]["20"] = [255, 0, 0]
    with pytest.raises(ValueError, match="evidence not bound"):
        v.ground("Click the red swatch", page, geo, reply())


def test_swatch_candidates_are_order_stable_after_journalling():
    obs, page, ids = sample()
    _, geo = v.frame(obs, ids, page)
    text = "Choose all shades of red."
    hint = v.ground(text, page, geo, reply(target="5"))
    assert hint["pixel_targets"] == ["3", "11"] and hint["target"] == "3"
    assert hint == v.ground(text, page, json.loads(trace.canonical_json(geo)), reply(target="5"))
    assert v.ground("Click blue.", page, geo, reply())["pixel_targets"] == ["5"]
    for goal in ("All shades except blue", "Select blue and black", "Choose red"):
        assert "pixel_targets" not in v.ground(goal, page, geo, reply())


def test_counting_equal_squares_requires_unambiguous_geometry_and_intent():
    obs, page, ids = sample()
    img = obs["screenshot"]
    img.paste("white", (0, 0, *img.size))
    for x, y in [(51, 45), (80, 45), (115, 56), (115, 75)]:
        img.paste("#50a0e2", (x, y, x + 11, y + 11))
    ImageDraw.Draw(img).rectangle((66, 51, 75, 53), fill="black")
    goal = "Count the total number of tiles."
    _, geo = v.frame(obs, ids, page)
    hint = v.ground(goal, page, geo, reply(answer="3", target="7"))
    assert (hint["answer"], hint["pixel_count"], hint["target"]) == ("4", 4, "")
    assert len(geo["repeated_tiles"]) == 4
    for instruction in ("Find 4 tiles.", "How many red cubes?", "Count only these blocks."):
        assert "pixel_count" not in v.ground(instruction, page, geo, reply())
    img.paste("magenta", (7, 12, 25, 30))
    _, mixed = v.frame(obs, ids, page)
    assert not mixed["repeated_tiles"]
    assert "pixel_count" not in v.ground(goal, page, mixed, reply())


def test_correcting_conflicting_target_by_unique_visible_label():
    obs, _, ids = sample()
    page = "\n".join(f"[{k}] button '{i}'" for i, k in enumerate(ids))
    _, geo = v.frame(obs, ids, page)
    raw = reply(answer="2", target="3")
    hint = v.ground("How many edges?", page, geo, raw)
    assert hint["target"] == hint["label_match"] == "5"
    assert not v.ground("Count", page, geo, reply(answer="9", target="3"))["target"]
    assert not v.ground("Count", page.replace("'1'", "'2'"), geo, raw)["target"]


def test_provenance_is_separate_from_visual_model_input(monkeypatch, tmp_path):
    obs, page, ids = sample()
    obs["extra_element_properties"]["3"]["visibility"] = 0
    png, geo = v.frame(obs, ids, page)
    responses = [reply(target="11"), reply(target="3")]
    client = httpx.Client

    def answer(req):
        body = json.loads(req.content)
        assert req.url.host == "127.0.0.1"
        assert body["model"] == v.MODEL == "qwen2.5vl:3b"
        content = body["messages"][1]
        assert base64.b64decode(content["images"][0]) == png
        context = json.loads(content["content"])
        assert "viewport_xy" not in context and "swatches_rgb" not in context
        assert context["centres_xy"] == geo["centres_xy"]
        assert "3" not in body["format"]["properties"]["target"]["enum"]
        return httpx.Response(
            200,
            json={
                "done": True,
                "done_reason": "stop",
                "model": v.MODEL,
                "message": {"role": "assistant", "content": responses.pop(0)},
                "prompt_eval_count": 75,
                "eval_count": 35,
            },
        )

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(answer), **kw)
    )
    args = (v.MODEL, "Click the blue box.", page, png, geo, ids, tmp_path)
    entry = {}
    result = v.perceive(*args, entry)
    assert result is not None
    assert json.loads(result) == entry["visual_hint"]
    assert entry["visual_hint"]["target"] == "5"
    assert json.loads(entry["vision_reply"])["target"] == "11"
    assert entry["visual_geometry"] == geo
    assert (tmp_path / "images" / (entry["image_sha256"] + ".png")).read_bytes() == png
    invalid = {}
    assert v.perceive(*args, invalid) is None
    assert "vision_error" in invalid and "visual_hint" not in invalid
    with pytest.raises(ValueError):
        v.perceive("unapproved", *args[1:], {})
    assert v.MAX_FRAMES == 2
