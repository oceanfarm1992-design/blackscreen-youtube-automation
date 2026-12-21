"""TikTok through Zernio: tested against a stand-in API (no network)."""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tamil_motivation"))
import tiktok as T  # noqa: E402

META = {"title": "உங்கள் மகிழ்ச்சியின் சாவி யார் கையில்? 🔑 | Tamil Motivation #shorts",
        "description": "lines...\n\n#எதிர்பார்ப்பு #TamilMotivation #தமிழ் #Motivation #TamilQuotes #LifeQuotes #shorts"}


class FakeZernio:
    """Records calls; answers like the documented API."""
    def __init__(self, accounts=None, post=(201, {"post": {"status": "published"}}), reject_ai_field=False):
        self.calls = []
        self.accounts = accounts if accounts is not None else [
            {"_id": "acc1", "platform": "tiktok", "username": "tamil_goal"},
            {"_id": "acc2", "platform": "instagram", "username": "x"}]
        self.post = post
        self.reject_ai_field = reject_ai_field

    def __call__(self, method, path, key, body=None, raw=None, content_type=None, full_url=None):
        self.calls.append((method, full_url or path, body, key))
        if method == "GET" and path == "/accounts":
            return 200, {"accounts": self.accounts}
        if path == "/media/presign":
            return 200, {"uploadUrl": "https://storage.example/put", "publicUrl": "https://cdn.example/v.mp4"}
        if method == "PUT":
            return 200, {}
        if path == "/posts":
            if self.reject_ai_field and T.AI_FIELD in str(body):
                return 400, {"error": f"unknown field {T.AI_FIELD}"}
            return self.post
        raise AssertionError(path)


def _video(tmp_path):
    p = tmp_path / "v.mp4"
    p.write_bytes(b"x" * 2048)
    return str(p)


def test_the_whole_flow(tmp_path):
    fake = FakeZernio()
    out = T.post_video(_video(tmp_path), META, "short",
                       env={"TIK_ZERNIO_API": "sk_test", "TIK_ZERNIO_ACCOUNT": "tamil_goal"}, call=fake, log=lambda *_: None)
    assert out == "posted"
    kinds = [(c[0], c[1]) for c in fake.calls]
    assert kinds == [("GET", "/accounts"), ("POST", "/media/presign"),
                     ("PUT", "https://storage.example/put"), ("POST", "/posts")]
    body = fake.calls[-1][2]
    assert body["platforms"] == [{"platform": "tiktok", "accountId": "acc1"}]
    assert body["mediaItems"] == [{"type": "video", "url": "https://cdn.example/v.mp4"}] and body["publishNow"] is True
    s = body["tiktokSettings"]
    assert s["privacy_level"] == "PUBLIC_TO_EVERYONE" and s["content_preview_confirmed"] and s["express_consent_given"]
    assert s[T.AI_FIELD] is True                                   # AI content is labelled
    assert all(c[3] == "sk_test" for c in fake.calls if c[0] != "PUT")


def test_no_key_or_no_account_never_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "CONFIRMED_ACCOUNT", "")                # as before the owner confirmed
    assert T.post_video(_video(tmp_path), META, env={}, call=FakeZernio()).startswith("skipped: no TIK_ZERNIO_API")
    none = FakeZernio(accounts=[{"_id": "a", "platform": "instagram", "username": "x"}])
    assert "no TikTok account" in T.post_video(_video(tmp_path), META, env={"TIK_ZERNIO_API": "k"}, call=none)
    one = FakeZernio()                                   # one TikTok account, NOT confirmed -> nothing posted
    unconfirmed = T.post_video(_video(tmp_path), META, env={"TIK_ZERNIO_API": "k"}, call=one)
    assert "waiting for you to confirm" in unconfirmed and "tamil_goal" in unconfirmed
    assert not [c for c in one.calls if c[1] in ("/media/presign", "/posts")]
    wrong = FakeZernio()
    assert "not among" in T.post_video(_video(tmp_path), META, env={"TIK_ZERNIO_API": "k", "TIK_ZERNIO_ACCOUNT": "other"}, call=wrong)
    two = FakeZernio(accounts=[{"_id": "a", "platform": "tiktok", "username": "one"},
                               {"_id": "b", "platform": "tiktok", "username": "two"}])
    assert "waiting for you to confirm" in T.post_video(_video(tmp_path), META, env={"TIK_ZERNIO_API": "k"}, call=two)
    picked = T.post_video(_video(tmp_path), META, env={"TIK_ZERNIO_API": "k", "TIK_ZERNIO_ACCOUNT": "two"}, call=two,
                          log=lambda *_: None)
    assert picked == "posted" and two.calls[-1][2]["platforms"][0]["accountId"] == "b"

    def boom(*a, **k):
        raise OSError("network down")
    assert T.post_video(_video(tmp_path), META, env={"TIK_ZERNIO_API": "k"}, call=boom).startswith("failed: OSError")


def test_failures_are_reported_honestly(tmp_path):
    env = {"TIK_ZERNIO_API": "k", "TIK_ZERNIO_ACCOUNT": "tamil_goal"}
    for post in ((207, {"platforms": [{"platform": "tiktok", "status": "failed", "error": "rejected by TikTok"}]}),
                 (201, {"post": {"platforms": [{"status": "failed", "error": "bad video"}]}}),
                 (401, {"error": "bad key"})):
        out = T.post_video(_video(tmp_path), META, env=env, call=FakeZernio(post=post), log=lambda *_: None)
        assert out.startswith("failed"), out


def test_ai_label_field_is_dropped_if_the_api_refuses_it(tmp_path):
    fake = FakeZernio(reject_ai_field=True)
    assert T.post_video(_video(tmp_path), META, env={"TIK_ZERNIO_API": "k", "TIK_ZERNIO_ACCOUNT": "tamil_goal"},
                        call=fake, log=lambda *_: None) == "posted"
    posts = [c for c in fake.calls if c[1] == "/posts"]
    assert len(posts) == 2 and T.AI_FIELD in posts[0][2]["tiktokSettings"] and T.AI_FIELD not in posts[1][2]["tiktokSettings"]
    assert "AI-made" in posts[1][2]["content"]                      # the caption still says it


def test_caption():
    c = T.caption(META, "short")
    assert c.startswith("உங்கள் மகிழ்ச்சியின் சாவி யார் கையில்?")
    assert "Follow for daily Tamil motivation." in c and "AI-made" in c
    assert "#TamilMotivation" in c and "#shorts" not in c and len(c) <= T.CAPTION_MAX
    assert "Music and vocals are AI-made." in T.caption(META, "song")


def test_key_names():
    assert T.api_key({"TIK_ZERNIO_API": " k "}) == "k" and T.api_key({"ZERNIO_API_KEY": "z"}) == "z"
    assert T.api_key({}) == ""


def test_tamil_app_posts_to_tiktok_after_facebook_and_only_after_youtube():
    src = open(os.path.join(REPO, "tamil_app.py"), encoding="utf-8").read()
    assert src.count("TT.post_video(") == 5          # Shorts, songs, stories, the one-off test post, and the story re-post
    assert src.index("P.upload_facebook(out, meta)") < src.index("TT.post_video(out, meta, \"short\"")
    assert "def tiktok_check" in src and "_tiktok_secrets()" in src
    assert src.count("if video_id") >= 4                                  # no cross-posting a skipped duplicate


def test_the_confirmed_page_is_the_one_that_posts(tmp_path):
    assert T.CONFIRMED_ACCOUNT == "6b151ac7a83455719797a5f0"           # premium_product5, confirmed by the owner
    accounts = [{"_id": "6b151ac7a83455719797a5f0", "platform": "tiktok", "username": "premium_product5"},
                {"_id": "other", "platform": "tiktok", "username": "someone_else"}]
    fake = FakeZernio(accounts=accounts)
    out = T.post_video(_video(tmp_path), META, "song", env={"TIK_ZERNIO_API": "k"}, call=fake, log=lambda *_: None)
    assert out == "posted"
    assert fake.calls[-1][2]["platforms"] == [{"platform": "tiktok", "accountId": "6b151ac7a83455719797a5f0"}]
    # a different account is never used, even if it is the only one connected
    only_other = FakeZernio(accounts=[accounts[1]])
    assert "not among" in T.post_video(_video(tmp_path), META, env={"TIK_ZERNIO_API": "k"}, call=only_other)


def test_the_tiktok_test_posts_only_to_tiktok_and_only_once_a_day():
    src = open(os.path.join(REPO, "tamil_app.py"), encoding="utf-8").read()
    body = src[src.index("def tiktok_test("):src.index("def tiktok_check(")]
    assert "TT.post_video(" in body and "upload_youtube" not in body and "upload_facebook" not in body
    assert "already tested" in body and "TIKTOK_TEST_DONE" in body        # a repeat does nothing
    wf = open(os.path.join(REPO, ".github", "workflows", "modal-tools.yml")).read()
    assert "tools/run-tiktok-test" in wf and "tiktok_test" in wf
