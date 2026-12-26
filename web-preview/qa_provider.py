"""One known HTTPS provider; used by the opt-in helper, never by the web process."""
from __future__ import annotations

import http.client
import json
import re
import ssl
import unicodedata

from shelf_answers import (AnswerRejected, MAX_EXCERPTS, MAX_EXCERPT_BYTES, MAX_OUTPUT_TOKENS,
                           MAX_REPLY_BYTES, MAX_WIRE_BYTES, MODEL, SYSTEM, _wire, plain, strict_json)

HOST = "api.deepseek.com"
POST_PATH = "/chat/completions"
ORIGIN = "https://api.deepseek.com"
ENDPOINT = ORIGIN + POST_PATH
CONTEXT_WINDOW=1_048_576
RESPONSE_LIMIT = 96 * 1024
TIMEOUT = 28
API_TOKEN_FORMAT = re.compile(r"[A-Za-z0-9_.-]{15,256}")

class ProviderUnavailable(RuntimeError):
    """No sensitive provider detail may leave the helper."""

def valid_operator_secret(secret):
    return type(secret) is str and API_TOKEN_FORMAT.fullmatch(secret) is not None

def wire_fields(blob: bytes):
    """Refuse anything other than the exact reviewable, single-turn wire shape."""
    obj=strict_json(blob,MAX_WIRE_BYTES)
    expected={"model","thinking","stream","max_tokens","response_format","temperature","messages"}
    if (type(obj) is not dict or set(obj)!=expected or obj["model"]!=MODEL or
        obj["thinking"]!={"type":"disabled"} or obj["stream"] is not False or
        obj["max_tokens"]!=MAX_OUTPUT_TOKENS or obj["response_format"]!={"type":"json_object"} or
        obj["temperature"]!=0):
        raise AnswerRejected("wire_not_the_fixed_text_only_request")
    rows=obj["messages"]
    if (type(rows) is not list or len(rows)!=2 or rows[0]!={"role":"system","content":SYSTEM} or
        type(rows[1]) is not dict or set(rows[1])!={"role","content"} or rows[1]["role"]!="user" or
        type(rows[1]["content"]) is not str):
        raise AnswerRejected("wire_not_one_question")
    user=strict_json(rows[1]["content"].encode("utf-8"),MAX_WIRE_BYTES)
    if (type(user) is not dict or set(user)!={"question","excerpts"} or
        not plain(user.get("question"),max_chars=360,max_bytes=820) or
        type(user["excerpts"]) is not list or not 1<=len(user["excerpts"])<=MAX_EXCERPTS):
        raise AnswerRejected("wire_question_or_excerpt_count_is_not_bounded")
    for i,clip in enumerate(user["excerpts"],1):
        if (type(clip) is not dict or set(clip)!={"id","text"} or clip["id"]!=f"E{i}" or
            type(clip["text"]) is not str or not 0<len(clip["text"].encode("utf-8"))<=MAX_EXCERPT_BYTES or
            not any(c.isalnum() for c in clip["text"]) or
            any(c!="\n" and (unicodedata.category(c).startswith("C") or
                 unicodedata.category(c) in {"Zl","Zp"}) for c in clip["text"])):
            raise AnswerRejected("wire_exceeds_a_necessary_original_fragment")
    if _wire(user["question"],user["excerpts"])!=blob:
        raise AnswerRejected("wire_drifted_from_what_the_app_reviews")
    return user

def _clean_response(payload,key):
    if key.encode("utf-8") in payload:
        raise ProviderUnavailable("response_refused")
    parsed=strict_json(payload,RESPONSE_LIMIT)
    if (type(parsed) is not dict or type(parsed.get("model")) is not str or
        not re.fullmatch(r"(?i)deepseek-(?:flash|v4(?:\.1)?-flash(?:-[0-9]{4})?)",parsed["model"])):
        raise ProviderUnavailable("unexpected_service_response")
    if key in json.dumps(parsed,ensure_ascii=False):
        raise ProviderUnavailable("response_refused")
    choices=parsed.get("choices")
    if (type(choices) is not list or len(choices)!=1 or type(choices[0]) is not dict or
        choices[0].get("finish_reason")!="stop" or type(choices[0].get("message")) is not dict):
        raise ProviderUnavailable("incomplete_service_response")
    response=choices[0]["message"].get("content")
    if type(response) is not str:
        raise ProviderUnavailable("service_response_not_text")
    clipped=response.encode("utf-8")
    result=strict_json(clipped,MAX_REPLY_BYTES)
    if type(result) is not dict or set(result)!={"state","claims"}:
        raise ProviderUnavailable("unexpected_citation_response")
    return clipped

def trusted_tls_context():
    # Verify the official host using system roots; do not inherit TLS key logging.
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_default_certs(ssl.Purpose.SERVER_AUTH)
    return ctx

class DeepSeekTransport:
    """A single bounded text POST. No alternate host, redirect, retry or proxy."""
    def __init__(self, *, open_connection=http.client.HTTPSConnection, context=trusted_tls_context):
        self.open_connection=open_connection
        self.context=context

    def send_once(self, approved_wire: bytes, key: str):
        wire_fields(approved_wire)
        if not valid_operator_secret(key) or key.encode("utf-8") in approved_wire:
            raise ProviderUnavailable("configuration_or_question_refused")
        conn=None
        try:
            conn=self.open_connection(HOST,port=443,timeout=TIMEOUT,context=self.context())
            conn.request("POST",POST_PATH,body=approved_wire,headers={
                "Authorization":"Bearer "+key,"Content-Type":"application/json","Accept":"application/json",
                "Accept-Encoding":"identity","Connection":"close",
            })
            response=conn.getresponse()
            if response.status!=200:
                raise ProviderUnavailable("attempt_not_successful")
            return _clean_response(response.read(RESPONSE_LIMIT+1),key)
        except Exception:
            raise ProviderUnavailable("approved_answer_attempt_did_not_complete") from None
        finally:
            if conn is not None:
                try:conn.close()
                except OSError:pass
