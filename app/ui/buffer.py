"""Small client for Buffer's GraphQL API (https://api.buffer.com).

Buffer cannot take file uploads, so videos are passed as public links (see hosting.py).
Everything here returns plain dicts and raises BufferError with a sentence the screen can show.
Nothing is sent anywhere except api.buffer.com, and the key only travels in the
Authorization header.
"""
import json
import urllib.error
import urllib.request

ENDPOINT = "https://api.buffer.com"
NETWORKS = ("x", "instagram", "tiktok")        # the channels this app publishes to
SERVICE_TO_NETWORK = {"twitter": "x", "x": "x", "instagram": "instagram", "tiktok": "tiktok",
                      "linkedin": "linkedin", "youtube": "youtube"}
FREE_PLAN_QUEUE = 10                            # scheduled posts per channel on the free plan


class BufferError(Exception):
    pass


def _post(key, query, variables=None, opener=None):
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    req = urllib.request.Request(ENDPOINT, data=body, method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "afroplay-clipper"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise BufferError("Buffer refused the key. Make a new one in Buffer under Settings, API, and paste it again.") from e
        if e.code == 429:
            raise BufferError("Buffer says too many requests. Wait a minute and try again.") from e
        raise BufferError(f"Buffer answered with an error ({e.code}).") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise BufferError("Could not reach Buffer. Check your internet connection.") from e
    except ValueError as e:
        raise BufferError("Buffer sent something unreadable.") from e


def gql(key, query, variables=None, opener=None):
    out = _post(key, query, variables, opener)
    if out.get("errors"):
        msg = "; ".join(str(e.get("message", e)) for e in out["errors"])[:400]
        low = msg.lower()
        if "unauthor" in low or "authenticat" in low:
            raise BufferError("Buffer refused the key. Make a new one in Buffer under Settings, API, and paste it again.")
        raise BufferError(f"Buffer said: {msg}")
    return out.get("data") or {}


def organizations(key, opener=None):
    d = gql(key, "query { account { organizations { id name } } }", opener=opener)
    return (d.get("account") or {}).get("organizations") or []


def channels(key, org_id, opener=None):
    """Every channel in the organization, with a 'network' label this app understands."""
    q = ("query($o: OrganizationId!) { channels(input: {organizationId: $o}) "
         "{ id name displayName service isDisconnected isLocked } }")
    rows = gql(key, q, {"o": org_id}, opener).get("channels") or []
    for c in rows:
        c["network"] = SERVICE_TO_NETWORK.get(str(c.get("service", "")).lower(), str(c.get("service", "")).lower())
        c["label"] = c.get("displayName") or c.get("name") or c["network"]
    return rows


def connect(key, opener=None):
    """Check the key and list channels. Returns {organization:{id,name}, channels:[...]}."""
    orgs = organizations(key, opener)
    if not orgs:
        raise BufferError("The key works but Buffer shows no organization on this account.")
    org = orgs[0]
    return {"organization": org, "channels": channels(key, org["id"], opener)}


def scheduled_count(key, org_id, channel_id, opener=None):
    """How many posts are waiting on this channel (free plan allows 10). Pages through results."""
    q = ("query($o: OrganizationId!, $c: [ChannelId!], $after: String) { posts(input: {organizationId: $o, "
         "sort: [{field: dueAt, direction: asc}], filter: {status: [scheduled], channelIds: $c}}, first: 100, after: $after) "
         "{ edges { node { id } } pageInfo { hasNextPage endCursor } } }")
    n, after = 0, None
    for _ in range(10):
        p = gql(key, q, {"o": org_id, "c": [channel_id], "after": after}, opener).get("posts") or {}
        n += len(p.get("edges") or [])
        info = p.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            break
        after = info.get("endCursor")
    return n


_CREATE = """
mutation($input: CreatePostInput!) {
  createPost(input: $input) {
    __typename
    ... on PostActionSuccess { post { id status dueAt } }
    ... on MutationError { message }
  }
}"""


def metadata_for(network):
    if network == "instagram":
        return {"instagram": {"type": "reel", "shouldShareToFeed": True}}
    if network == "x":
        return {"twitter": {"thread": []}}
    return None


def build_input(channel_id, network, text, video_url, due_at=None, draft=False, queue=False):
    """The createPost input. Draft: saved in Buffer for review. Queue: the channel's next open slot in
    its Buffer posting schedule. Otherwise scheduled for due_at (UTC ISO)."""
    inp = {"channelId": channel_id, "text": text, "schedulingType": "automatic",
           "assets": [{"video": {"url": video_url}}]}
    md = metadata_for(network)
    if md:
        inp["metadata"] = md
    if draft:
        inp.update(mode="addToQueue", saveToDraft=True)
    elif queue:
        inp.update(mode="addToQueue")
    else:
        if not due_at:
            raise BufferError("A time is needed to schedule.")
        inp.update(mode="customScheduled", dueAt=due_at)
    return inp


def create_post(key, channel_id, network, text, video_url, due_at=None, draft=False, opener=None, queue=False):
    res = gql(key, _CREATE, {"input": build_input(channel_id, network, text, video_url, due_at, draft, queue)}, opener)
    r = res.get("createPost") or {}
    if r.get("post"):
        return {"id": r["post"].get("id"), "status": r["post"].get("status"), "dueAt": r["post"].get("dueAt")}
    raise BufferError(r.get("message") or f"Buffer did not accept the post ({r.get('__typename') or 'unknown reason'}).")


def schema_check(key, opener=None):
    """Ask Buffer's own schema whether the fields this client relies on still exist.
    Returns a list of problems (empty = fine). Lets the app say 'Buffer changed' instead of failing oddly."""
    q = '{ a: __type(name: "CreatePostInput") { inputFields { name } } b: __type(name: "PostStatus") { enumValues { name } } }'
    d = gql(key, q, opener=opener)
    problems = []
    fields = {f["name"] for f in (d.get("a") or {}).get("inputFields", [])}
    for need in ("channelId", "text", "schedulingType", "mode", "dueAt", "saveToDraft", "assets", "metadata"):
        if need not in fields:
            problems.append(f"Buffer no longer lists the post field '{need}'.")
    states = {v["name"] for v in (d.get("b") or {}).get("enumValues", [])}
    if states and "scheduled" not in states:
        problems.append("Buffer no longer has a 'scheduled' status.")
    return problems
