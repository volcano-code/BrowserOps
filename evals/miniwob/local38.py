"""Strictly local 32B JSON choices, with within-task identical-input controls for ablations."""

from __future__ import annotations

import json
import os

import httpx
import jsonschema

from evals.miniwob import inference33, rank37
from evals.miniwob import panels38 as p


def options():
    params = dict(
        num_ctx=p.CONTEXT,
        num_batch=128,
        num_predict=900,
        temperature=0,
        seed=38,
        num_thread=int(os.environ.get("BROWSEROPS_R1_THREADS", "8")),
    )
    if "BROWSEROPS_R1_GPU" in os.environ:
        params["num_gpu"] = int(os.environ["BROWSEROPS_R1_GPU"])
    return params


def signature(req):
    # Preserve schema field order as this can affect constrained decoding.
    return inference33.digest(
        json.dumps([req.messages, req.response_schema, req.max_output_tokens], ensure_ascii=False)
    )


def cached(turns):
    return {
        (t["stage"], t["input_sha"]): t for t in turns if not t.get("error") and not t.get("shared")
    }


class Local(inference33.Inference):
    def __init__(self, transport=None):
        self.model = p.MODEL
        self.cloud = False
        self.client = httpx.Client(
            base_url=rank37.endpoint("BROWSEROPS_R1_PORT", 11434),
            timeout=600,
            trust_env=False,
            transport=transport,
        )
        self.reset([])

    def reset(self, parent):
        self.decisions = []
        self.parent = cached(parent)

    def check(self):
        data = super().check()
        if data["digest"] != p.DIGEST:
            raise ValueError("wrong local 32B weights")
        return dict(**data, options=options())

    def _one(self, req, entry):
        stamp = signature(req)
        entry.update(input_sha=stamp, shared=False)
        original = self.parent.get((entry["stage"], stamp))
        if original is not None:
            entry.update(input_tokens=0, output_tokens=0, shared=True, served=self.model)
            jsonschema.Draft202012Validator(req.response_schema).validate(original["reply"])
            return original["reply"].copy()
        body = dict(
            model=self.model,
            messages=req.messages,
            stream=False,
            think=False,
            format=req.response_schema,
            options={**options(), "num_predict": min(req.max_output_tokens, 900)},
        )
        result = self.client.post("/api/chat", json=body).raise_for_status().json()
        n, m = result.get("prompt_eval_count"), result.get("eval_count")
        if (
            result.get("model") != self.model
            or result.get("done") is not True
            or result["message"].get("thinking")
            or type(n) is not int
            or type(m) is not int
            or min(n, m) < 1
            or n + m > p.CONTEXT
        ):
            raise inference33.Unavailable("unexpected local response")
        text = result["message"]["content"]
        entry.update(
            served=self.model,
            input_tokens=n,
            output_tokens=m,
            raw=text,
            stop=result["done_reason"],
            ns=result["total_duration"],
        )
        if result["done_reason"] != "stop":
            raise ValueError("truncated response")
        value = json.loads(text)
        jsonschema.Draft202012Validator(req.response_schema).validate(value)
        return value
