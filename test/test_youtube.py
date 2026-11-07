"""Checks the YouTube voice commands reach the right action, with yt-dlp and the player stubbed out,
and (with --live) that yt-dlp really finds things:
  python test/test_youtube.py           # offline
  python test/test_youtube.py --live    # also searches YouTube (needs yt-dlp in YTDLP_DIR)
"""
import os
import sys
import tempfile

STATE = tempfile.mkdtemp()
os.environ.update(JARVIS_STATE=STATE, JARVIS_RUN=STATE, JARVIS_CONF=os.path.join(STATE, "none.conf"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "overlay", "opt", "car-jarvis"))

from carjarvis import brain, player, youtube  # noqa: E402

fails = 0
played = []


def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
    fails += 0 if ok else 1


def video(n, duration=240, channel="Someone"):
    vid = f"vid{n:08d}"[-11:].rjust(11, "x")
    return {"kind": "video", "id": vid, "title": f"Video {n}", "channel": channel, "duration": duration,
            "url": youtube.watch_url(vid), "thumb": ""}


def stub():
    youtube.ready = lambda: True
    youtube.search = lambda q, limit=8: [dict(video(1), title=f"Top hit for {q}")]
    youtube.channel_videos = lambda name, limit=10: ({"title": name.title()}, [video(2), video(3)])
    youtube.mix = lambda v, limit=25: [v, video(4), video(5)]
    youtube.feed = lambda name, limit=25: [video(6), video(7)]
    youtube.find_playlist = lambda name: {"title": name.title(), "url": "https://www.youtube.com/playlist?list=PLx"} if name == "road trip" else None
    youtube.playlist = lambda url, limit=50: [video(8), video(9)]
    youtube.podcast = lambda q: [video(10, duration=5400, channel="Huberman Lab")]
    player.play = lambda urls, headers=None, start=0: played.append((list(urls), headers, start))
    player.command = lambda *a, **k: None
    player.current_path = lambda: None
    brain.append_mix = lambda v: None


def say(text):
    played.clear()
    return brain.handle(text, do_speak=False)


def main():
    stub()
    cases = [
        ("play bob marley on youtube", "yt_play"),
        ("youtube lofi hip hop", "yt_play"),
        ("play the latest video from mkbhd", "yt_latest"),
        ("play the newest from veritasium on youtube", "yt_latest"),
        ("play the huberman lab podcast", "yt_podcast"),
        ("play my subscriptions", "yt_feed"),
        ("play my youtube watch later", "yt_feed"),
        ("play my liked videos on youtube", "yt_feed"),
        ("play youtube playlist road trip", "yt_playlist"),
        ("play my playlist road trip on youtube", "yt_playlist"),
        ("play a mix of bob marley", "yt_mix"),
        ("resume my podcast", "yt_resume"),
        # As speech recognition writes them (it doesn't know "YouTube" as one word):
        ("hey jarvis play bob marley on you tube", "yt_play"),
        ("you tube lofi hip hop", "yt_play"),
        ("play my you tube playlist road trip", "yt_playlist"),
        ("open you tube", "open_screen"),
        ("show me the map", "open_screen"),
        ("what does the time", "tell_time"),
        ("was a time now", "tell_time"),
        ("how much time is left on the timer", "timer_left"),
    ]
    for text, want in cases:
        r = say(text)
        check(f"'{text}' -> {want}", r["intent"] == want, f"{r['intent']}: {r['reply']}")

    r = say("play bob marley on youtube")
    check("plays the top result", played and played[0][0] == [youtube.stream_url(video(1)["id"])], r["reply"])
    check("never sends Jellyfin's key to YouTube", played and not played[0][1])
    r = say("play the huberman lab podcast")
    check("podcast is played", played and "Huberman Lab" in r["reply"], r["reply"])

    youtube.save_position(video(10)["id"], 1800, 5400, "Video 10")
    r = say("play the huberman lab podcast")
    check("a long video resumes where it stopped", played and played[0][2] == 1800 and "30 minutes in" in r["reply"], r["reply"])
    r = say("resume my podcast")
    check("'resume my podcast' finds it", played and played[0][2] == 1800, r["reply"])
    youtube.save_position(video(10)["id"], 5390, 5400, "Video 10")
    check("a finished video forgets its place", youtube.resume_position(video(10)["id"]) == 0)

    youtube.find_playlist = lambda name: None
    r = say("play youtube playlist nothing")
    check("explains a missing playlist", "couldn't find a playlist" in r["reply"], r["reply"])

    def no_account(name, limit=25):
        raise youtube.YouTubeError("that needs your YouTube account: sign in from Settings on the dashboard")
    youtube.feed = no_account
    r = say("play my subscriptions")
    check("explains the sign-in when there are no cookies", r["reply"].startswith("That needs your YouTube account"), r["reply"])

    check("library music still goes to Jellyfin", say("play bob marley")["intent"] == "play_query")
    check("no cookies until they're installed", not youtube.has_cookies())
    os.makedirs(youtube.YT_DIR, exist_ok=True)
    open(youtube.COOKIES, "w").write("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tX\tY\n")
    check("... and used once installed", youtube.has_cookies())

    if "--live" in sys.argv:
        import importlib
        importlib.reload(youtube)
        os.remove(youtube.COOKIES)
        hits = youtube.search("bob marley waiting in vain", 3)
        check("live: search finds videos", len(hits) == 3 and all(len(h["id"]) == 11 for h in hits), hits[0]["title"] if hits else "")
        ch, vids = youtube.channel_videos("mkbhd", 2)
        check("live: finds a channel's latest", ch and vids, ch and ch["title"])

    print(f"\n{fails} failed")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
