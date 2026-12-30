"""Public hosting for clip videos on Cloudflare R2.

Buffer cannot take a file upload: it downloads the video from a public https link when it
publishes. So each clip is copied to an R2 bucket and the link is handed to Buffer.
R2 speaks the S3 protocol, so boto3 does the work.

Only the finished clip video is ever uploaded, and only when the user chooses to schedule it.
"""
import re
from pathlib import Path

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

FIELDS = ("account_id", "access_key_id", "secret_access_key", "bucket", "public_base")
KEY_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")


class HostingError(Exception):
    pass


def configured(cfg):
    return all((cfg or {}).get(f) for f in FIELDS)


def clean(cfg):
    """Trim the values the user pasted and make the public link tidy."""
    out = {f: str((cfg or {}).get(f) or "").strip() for f in FIELDS}
    out["account_id"] = out["account_id"].replace("https://", "").split(".")[0]
    out["public_base"] = out["public_base"].rstrip("/")
    return out


def _client(cfg):
    return boto3.client(
        "s3",
        endpoint_url=f"https://{cfg['account_id']}.r2.cloudflarestorage.com",
        aws_access_key_id=cfg["access_key_id"],
        aws_secret_access_key=cfg["secret_access_key"],
        region_name="auto",
        config=BotoConfig(retries={"max_attempts": 3}, connect_timeout=10, read_timeout=60,
                          signature_version="s3v4"),
    )


def _explain(e):
    """A plain-English reason instead of a boto traceback."""
    if isinstance(e, ClientError):
        code = e.response.get("Error", {}).get("Code", "")
        if code in ("InvalidAccessKeyId", "SignatureDoesNotMatch", "AccessDenied", "403"):
            return "Cloudflare refused the keys. Check the Access Key ID, the Secret and that the token covers this bucket with Object Read & Write."
        if code in ("NoSuchBucket", "404"):
            return "Cloudflare could not find that bucket name."
        return f"Cloudflare said: {code or e}"
    return "Could not reach Cloudflare. Check the Account ID and your internet connection."


def public_url(cfg, key):
    return f"{cfg['public_base']}/{key}"


def upload(cfg, path, key, content_type="video/mp4", on_bytes=None):
    """Copy one file into the bucket and return its public link. on_bytes(n) is told each chunk sent."""
    if not configured(cfg):
        raise HostingError("Hosting isn't set up yet. Finish the Cloudflare section on the Publishing page.")
    if not KEY_RE.match(key):
        raise HostingError("Bad file name for hosting.")
    p = Path(path)
    if not p.is_file():
        raise HostingError(f"{p.name} is missing.")
    try:
        _client(cfg).upload_file(str(p), cfg["bucket"], key, ExtraArgs={"ContentType": content_type}, Callback=on_bytes)
    except (BotoCoreError, ClientError) as e:
        raise HostingError(_explain(e)) from e
    return public_url(cfg, key)


def delete(cfg, key):
    try:
        _client(cfg).delete_object(Bucket=cfg["bucket"], Key=key)
    except (BotoCoreError, ClientError) as e:
        raise HostingError(_explain(e)) from e


def test(cfg, http_get=None):
    """Upload a tiny file, fetch it through the public link, delete it. Returns a list of
    (step, ok, detail) so the screen can show exactly which part is wrong."""
    steps = []
    if not configured(cfg):
        return [("Settings", False, "Fill in every field first.")]
    key = "clipper-test/hello.txt"
    c = _client(cfg)
    try:
        c.put_object(Bucket=cfg["bucket"], Key=key, Body=b"AfroPlay Clipper test", ContentType="text/plain")
        steps.append(("Upload to the bucket", True, ""))
    except (BotoCoreError, ClientError) as e:
        return [("Upload to the bucket", False, _explain(e))]
    url = public_url(cfg, key)
    try:
        if http_get is None:
            import urllib.request
            req = urllib.request.Request(url, headers={"User-Agent": "clipper-test"})
            body = urllib.request.urlopen(req, timeout=15).read()
        else:
            body = http_get(url)
        ok = body == b"AfroPlay Clipper test"
        steps.append(("Open it through the public link", ok, "" if ok else "The link answered, but with something else."))
    except Exception as e:  # noqa: BLE001 - any failure here means the public link is wrong
        steps.append(("Open it through the public link", False,
                      "The public link did not work. Turn on the bucket's public URL in Cloudflare, "
                      f"then check the link you entered. ({type(e).__name__})"))
    try:
        c.delete_object(Bucket=cfg["bucket"], Key=key)
        steps.append(("Clean up", True, ""))
    except (BotoCoreError, ClientError) as e:
        steps.append(("Clean up", False, _explain(e)))
    return steps
