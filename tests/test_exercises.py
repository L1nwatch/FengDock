import re
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from app.main import app

client = TestClient(app)


def test_homepage_exercises_link_describes_the_training_plan():
    response = client.get("/")

    assert response.status_code == 200
    assert 'data-description="腰背、肩胛与手臂训练"' in response.text
    assert 'href="/exercises/"' in response.text


def test_exercises_get_returns_app():
    response = client.get("/exercises/")

    assert response.status_code == 200
    body = response.text
    assert '<h1 id="home-title">腰背、肩胛与手臂训练</h1>' in body
    assert 'id="start-button"' in body
    assert 'id="feedback-form"' in body
    assert 'name="feedback" value="+"' in body
    assert 'name="feedback" value="0"' not in body
    assert 'name="feedback" value="-"' in body
    assert 'id="recovery-panel"' not in body
    assert 'id="measurement-form"' not in body
    assert "/static/exercises/app.js" in body


def test_exercises_head_returns_ok():
    response = client.head("/exercises/")

    assert response.status_code == 200
    assert response.text == ""


def test_legacy_exercises_route_redirects_to_namespace():
    response = client.get("/tools/exercises", follow_redirects=False)

    assert response.status_code == 308
    assert response.headers["location"] == "/exercises/"


@pytest.fixture
def exercise_page():
    def serve(route):
        path = route.request.url.removeprefix("http://localhost")
        response = client.get(path)
        route.fulfill(
            status=response.status_code,
            content_type=response.headers.get("content-type", "text/plain"),
            body=response.content,
        )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            reduced_motion="reduce",
            timezone_id="America/Toronto",
        )
        page = context.new_page()
        page.route("http://localhost/**", serve)
        page.clock.install(time=datetime(2026, 2, 1, 12, tzinfo=timezone.utc))
        yield page
        browser.close()


@pytest.mark.e2e
def test_restored_home_updates_without_repeating_todays_workout(exercise_page):
    page = exercise_page
    page.clock.set_system_time(datetime(2026, 12, 18, 15, 13, tzinfo=timezone.utc))
    page.add_init_script("""(() => {
        const key = "fengdock.exercises.v1";
        if (localStorage.getItem(key)) return;
        const session = (day, ids) => {
            const timestamp = day + "T13:56:00.000Z";
            return {id: day, timestamp, records: ids.map(id => ({
                id: id + day, exercise_id: id, timestamp, day, attempted: true, completed: true,
                feedback: "+", epoch: 0, eligible: true, prescribed_dose: {slot: 0},
            }))};
        };
        localStorage.setItem(key, JSON.stringify({
            version: 7, voiceEnabled: false,
            lastRehabReceipt: {day: "2026-12-18", daily_status: "completed"},
            sessions: [
                session("2026-12-18", ["wall_slide","glute_bridge","supine_march","serratus_punch",
                    "seated_cat_cow","shoulder_rolls","band_curl"]),
                session("2026-12-14", ["band_triceps_pushdown"]),
                session("2026-12-11", ["band_curl"]),
            ],
            exercises: {band_curl: {level: 3, reps: 10}, band_triceps_pushdown: {level: 1}},
        }));
    })();""")
    url = "http://localhost/exercises/"
    html = client.get("/exercises/").text
    version = re.search(r'/static/exercises/app\.js\?v=(\d+)', html)[1]
    stale = html.replace(f"app.js?v={version}", "app.js?v=1")
    page.route(url, lambda route: route.fulfill(body=stale, content_type="text/html"), times=1)
    page.goto(url)
    expect(page.locator("#start-button")).to_be_disabled()
    before = page.evaluate('localStorage.getItem("fengdock.exercises.v1")')
    page.evaluate('document.dispatchEvent(new Event("visibilitychange"))')
    page.wait_for_url(f"{url}?v={version}", timeout=5000)
    expect(page.locator("#start-button")).to_be_disabled()
    expect(page.locator("#daily-sync")).to_contain_text("Daily 已勾选")
    expect(page.locator("#plan-list")).not_to_contain_text("恢复")
    curl = page.locator('[data-exercise="band_curl"]')
    pushdown = page.locator('[data-exercise="band_triceps_pushdown"]')
    expect(curl).to_contain_text("12月21日 08:56")
    expect(curl).to_contain_text("进阶进度 2 / 3")
    expect(pushdown).to_contain_text("进阶进度 1 / 3")
    expect(pushdown).to_contain_text("顺延")
    assert page.evaluate('localStorage.getItem("fengdock.exercises.v1")') == before
    page.clock.set_system_time(datetime(2026, 12, 19, 15, tzinfo=timezone.utc))
    page.evaluate('window.dispatchEvent(new PageTransitionEvent("pageshow", {persisted:true}))')
    page.evaluate('document.dispatchEvent(new Event("visibilitychange"))')
    expect(pushdown).to_contain_text("已加入今日训练")
    expect(curl).to_have_attribute("data-due", "false")


@pytest.mark.e2e
def test_pending_update_cannot_interrupt_training_or_feedback(exercise_page):
    page = exercise_page
    page.goto("http://localhost/exercises/")
    page.locator("#voice-toggle").click()
    page.evaluate("""() => {
        const original = window.fetch;
        window.checks = 0;
        window.fetch = (url, options) => {
            if (url !== "/exercises/") return original(url, options);
            window.checks++;
            return new Promise(resolve => {
                window.releaseCheck = () => resolve(new Response(
                    '<script type="module" src="/static/exercises/app.js?v=99999"></script>'
                ));
            });
        };
        window.dispatchEvent(new PageTransitionEvent("pageshow", {persisted:true}));
    }""")
    assert page.evaluate("window.checks") == 1
    page.locator("#start-button").click()
    page.evaluate("""() => {
        window.releaseCheck();
        document.dispatchEvent(new Event("visibilitychange"));
    }""")
    page.locator("#complete-exercise").click()
    page.evaluate('window.dispatchEvent(new Event("online"))')
    expect(page.locator("#feedback-view")).to_be_visible()
    assert page.evaluate("window.checks") == 1
    assert page.url == "http://localhost/exercises/"


@pytest.mark.e2e
def test_mobile_exercise_feedback_has_two_options_and_no_followup(exercise_page):
    page = exercise_page
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("http://localhost/exercises/")
    expect(page.locator(".plan-group h3")).to_have_text(["站姿", "仰卧", "坐姿"])
    expect(page.locator(".plan-item")).to_have_count(8)
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    page.locator("#voice-toggle").click()

    bridge = page.locator('[data-exercise="glute_bridge"]')
    bridge.get_by_role("button", name="已完成", exact=True).click()
    expect(page.locator("#feedback-choices button")).to_have_count(2)
    expect(page.locator('[value="+"]')).to_contain_text("合适")
    expect(page.locator('[value="-"]')).to_contain_text("不合适")
    page.locator('[value="-"]').click()
    page.locator("#done-button").click()
    expect(bridge).not_to_contain_text("已暂停")
    expect(bridge).to_have_attribute("data-due", "false")

    page.clock.set_system_time(datetime(2026, 2, 2, 12, tzinfo=timezone.utc))
    page.reload()
    expect(bridge).to_have_attribute("data-due", "true")
    expect(bridge.get_by_role("button", name="开始引导")).to_be_visible()
    expect(page.locator("#home-view")).not_to_contain_text("恢复确认")
    expect(page.locator("#home-view")).not_to_contain_text("症状加重")
    expect(page.locator("#home-view")).not_to_contain_text("上臂围度")
    page.locator("#history-button").click()
    expect(page.locator("#history-content")).to_contain_text("− 不合适")
    expect(page.locator("#history-content")).not_to_contain_text("报告加重")
    page.get_by_role("button", name="撤销反馈").click()
    page.get_by_role("button", name="重新反馈").click()
    page.locator('[value="+"]').click()
    expect(page.locator("#history-content")).to_contain_text("+ 合适")
    page.locator("#close-history").click()
    expect(bridge).to_contain_text("进阶进度 1 / 7")
    assert errors == []


@pytest.mark.e2e
def test_one_workout_starts_six_or_seven_exercises_with_formal_curl_last(exercise_page):
    page = exercise_page
    page.clock.set_system_time(datetime(2026, 2, 2, 12, tzinfo=timezone.utc))
    page.goto("http://localhost/exercises/")
    page.locator("#voice-toggle").click()
    curl = page.locator('[data-exercise="band_curl"]')
    expect(curl).to_contain_text("每侧 2 组 × 8 次")
    expect(curl.get_by_role("button", name="开始引导")).to_have_count(0)
    expect(curl.locator("button")).to_have_count(0)

    start = page.locator("#start-button")
    skip = page.locator("#skip-exercise-button")
    start.click()
    for display_index, name in enumerate([
        "Wall Slide", "Glute Bridge", "Supine March", "Supine Serratus Punch",
        "Seated Cat-Cow", "Shoulder Rolls", "Seated Resistance Band Biceps Curl",
    ], start=1):
        expect(page.locator("#exercise-position")).to_have_text(f"{display_index} / 7")
        expect(page.locator("#exercise-name")).to_contain_text(name)
        if display_index < 7:
            skip.click()
    expect(page.locator("#step-instruction")).not_to_contain_text("试做")
    page.locator("#complete-exercise").click()
    page.locator('[value="+"]').click()
    page.locator("#done-button").click()

    for day, count in [(3, 7), (5, 7)]:
        page.clock.set_system_time(datetime(2026, 2, day, 12, 5, tzinfo=timezone.utc))
        page.reload()
        expect(start).to_contain_text(f"{count} 个动作")
        start.click()
        expect(page.locator("#exercise-position")).to_have_text(f"1 / {count}")


@pytest.mark.e2e
def test_archived_exercise_is_migrated_and_visible_in_history(exercise_page):
    page = exercise_page
    page.add_init_script(
        """(() => {
            const key = "fengdock.exercises.v1";
            if (localStorage.getItem(key)) return;
            localStorage.setItem(key, JSON.stringify({
                version: 2, levels: {static_plank: 4},
                sessions: [{
                    id: "previous", timestamp: "2026-01-01T12:00:00.000Z",
                    records: [{
                        exercise_id: "static_plank", level: 4, feedback: "good",
                        completed: true, prescribed_dose: {sets: 3, holdSeconds: 45}
                    }]
                }]
            }));
        })();"""
    )
    page.goto("http://localhost/exercises/")
    expect(page.locator(".plan-item")).to_have_count(8)
    expect(page.locator("#plan-list")).not_to_contain_text("Static Plank")
    page.locator("#history-button").click()
    history = page.locator("#history-content")
    expect(history).to_contain_text("Static Plank · 平板支撑 · 已归档 · L4")
    expect(history).to_contain_text("保持 45 秒")
    expect(history).to_contain_text("没问题")
    page.wait_for_function(
        """() => JSON.parse(localStorage.getItem("fengdock.exercises.v1")).version === 8"""
    )


@pytest.mark.e2e
def test_cat_cow_phases_count_down_and_reuse_downloads(exercise_page):
    page = exercise_page
    page.add_init_script(
        """{
            window.exerciseAudio = [];
            window.exerciseClipsDecoded = 0;
            const decode = AudioContext.prototype.decodeAudioData;
            AudioContext.prototype.decodeAudioData = async function (...args) {
                const buffer = await decode.apply(this, args);
                window.exerciseClipsDecoded += 1;
                return buffer;
            };
            const start = AudioBufferSourceNode.prototype.start;
            AudioBufferSourceNode.prototype.start = function (...args) {
                window.exerciseAudio.push((args[2] ?? this.buffer.duration) / this.playbackRate.value);
                return start.apply(this, args);
            };
        }"""
    )
    clip_count = len(client.get("/static/exercises/audio/manifest.json").json()["cues"])
    requested = []
    page.on("request", lambda request: requested.append(request.url) if request.url.endswith(".mp3") else None)
    with page.expect_response(lambda response: "/cat_cow_arch." in response.url):
        page.goto("http://localhost/exercises/")
    page.wait_for_function(
        r"""() => new Promise(resolve => {
            const request = indexedDB.open("fengdock-exercise-clips", 1);
            request.onsuccess = () => {
                const database = request.result;
                const store = database.transaction("clips").objectStore("clips");
                const keys = store.getAllKeys();
                keys.onsuccess = () => {
                    database.close();
                    resolve(keys.result.filter(key => /^(cat_cow_(cat|arch)|countdown_[123])\./.test(key)).length === 5);
                };
                keys.onerror = () => resolve(false);
            };
            request.onerror = () => resolve(false);
        })"""
    )

    def check_cat_cow_cues():
        page.locator('[data-exercise="seated_cat_cow"]').get_by_role("button", name="开始引导").click()
        page.wait_for_function("count => window.exerciseClipsDecoded === count", arg=clip_count)
        page.clock.run_for(8100)
        expect(page.locator("#step-instruction")).to_contain_text("猫式")
        expect(page.locator("#round-label")).to_contain_text("第 1/8 次")
        first_phase_end = page.evaluate("window.exerciseAudio.length")
        page.clock.run_for(5000)
        countdown = page.evaluate("start => window.exerciseAudio.slice(start)", first_phase_end)
        assert len(countdown) == 3 and all(length < 1 for length in countdown)
        page.clock.run_for(1000)
        expect(page.locator("#step-instruction")).to_contain_text("牛式")
        expect(page.locator("#round-label")).to_contain_text("第 1/8 次")
        assert page.evaluate("window.exerciseAudio.at(-1)") > 1
        page.clock.run_for(3000)
        assert page.evaluate("window.exerciseAudio.at(-1)") < 1

    check_cat_cow_cues()
    for cue in ("cat_cow_cat", "cat_cow_arch", "countdown_3"):
        assert sum(f"/{cue}." in url for url in requested) == 1
    requested.clear()
    page.reload()
    check_cat_cow_cues()
    assert requested == []


    page.reload()
    wall = page.locator('[data-exercise="wall_slide"]')
    wall.get_by_role("button", name="开始引导").click()
    page.wait_for_function("count => window.exerciseClipsDecoded === count", arg=clip_count)
    page.clock.run_for(8100)
    expect(page.locator("#step-instruction")).to_contain_text("手沿墙上滑")
    before = page.evaluate("window.exerciseAudio.length")
    page.clock.run_for(4000)
    countdown = page.evaluate("start => window.exerciseAudio.slice(start)", before)
    assert len(countdown) == 3 and all(length < 1 for length in countdown)

    page.reload()
    march = page.locator('[data-exercise="supine_march"]')
    march.get_by_role("button", name="开始引导").click()
    advance = page.locator("#skip-step-button")
    advance.click()
    expect(page.locator("#step-instruction")).to_contain_text("左侧 · 轻抬一脚")
    advance.click()
    expect(page.locator("#step-instruction")).to_contain_text("左侧 · 保持 2 秒")
    advance.click()
    expect(page.locator("#step-instruction")).to_contain_text("左侧 · 缓慢回位")
    advance.click()
    expect(page.locator("#step-instruction")).to_contain_text("右侧 · 轻抬一脚")


    for exercise_id, expected_steps, first_rep in [
        ("shoulder_rolls", ("向前", "向后"), 4),
        ("serratus_punch", ("左侧", "右侧"), 4),
    ]:
        page.reload()
        exercise = page.locator(f'[data-exercise="{exercise_id}"]')
        exercise.get_by_role("button", name="开始引导").click()
        page.wait_for_function("count => window.exerciseClipsDecoded === count", arg=clip_count)
        page.clock.run_for(8100)
        expect(page.locator("#step-instruction")).to_contain_text(expected_steps[0])
        expect(page.locator("#countdown")).to_have_text(str(first_rep))
        start_index = page.evaluate("window.exerciseAudio.length")
        page.clock.run_for(3000)
        spoken = page.evaluate("start => window.exerciseAudio.slice(start)", start_index)
        assert len(spoken) == 3 and all(length < 1 for length in spoken)
        if exercise_id == "shoulder_rolls":
            page.clock.run_for(17000)
            expect(page.locator("#step-instruction")).to_contain_text("向后")
            expect(page.locator("#countdown")).to_have_text("4")
            start_index = page.evaluate("window.exerciseAudio.length")
            page.clock.run_for(3000)
            spoken = page.evaluate("start => window.exerciseAudio.slice(start)", start_index)
            assert len(spoken) == 3 and all(length < 1 for length in spoken)


@pytest.mark.e2e
def test_mobile_audio_recovers_from_interruptions_and_rebuilds_stuck_context(exercise_page):
    page = exercise_page
    page.add_init_script(
        """{
            window.exerciseContexts = [];
            window.exercisePlayedClips = 0;
            const NativeContext = window.AudioContext;
            window.AudioContext = new Proxy(NativeContext, {
                construct(target, args) {
                    const context = Reflect.construct(target, args);
                    const state = Object.getOwnPropertyDescriptor(BaseAudioContext.prototype, "state").get.bind(context);
                    const resume = context.resume.bind(context);
                    const item = { context, override: null, stuck: false, resumeCalls: 0 };
                    Object.defineProperty(context, "state", { get: () => item.override ?? state() });
                    context.resume = () => {
                        item.resumeCalls += 1;
                        if (item.stuck) return new Promise(() => {});
                        item.override = null;
                        return resume();
                    };
                    window.exerciseContexts.push(item);
                    return context;
                }
            });
            const start = AudioBufferSourceNode.prototype.start;
            AudioBufferSourceNode.prototype.start = function (...args) {
                window.exercisePlayedClips += 1;
                return start.apply(this, args);
            };
        }"""
    )
    errors = []
    requested = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda request: requested.append(request.url) if request.url.endswith(".mp3") else None)
    page.goto("http://localhost/exercises/")
    page.locator("#start-button").click()
    page.wait_for_function("window.exercisePlayedClips >= 1")
    page.wait_for_function(
        """async () => {
            const response = await fetch("/static/exercises/audio/manifest.json");
            const manifest = await response.json();
            return new Promise(resolve => {
                const request = indexedDB.open("fengdock-exercise-clips", 1);
                request.onsuccess = () => {
                    const database = request.result;
                    const keys = database.transaction("clips").objectStore("clips").getAllKeys();
                    keys.onsuccess = () => {
                        database.close();
                        resolve(Object.values(manifest.cues).every(cue => keys.result.includes(cue.file)));
                    };
                };
            });
        }"""
    )
    page.locator("#pause-button").click()

    # Simulate the interrupted state used by mobile browsers after another app takes audio.
    resume_calls = page.evaluate("window.exerciseContexts[0].resumeCalls")
    page.evaluate(
        """async () => {
            const item = window.exerciseContexts[0];
            await item.context.suspend();
            item.override = "interrupted";
            document.dispatchEvent(new Event("visibilitychange"));
        }"""
    )
    # WebKit may require a fresh gesture even after a foreground resume attempt.
    played = page.evaluate("window.exercisePlayedClips")
    page.locator("#pause-button").click()
    page.wait_for_function("window.exerciseContexts[0].context.state === 'running'")
    assert page.evaluate("window.exerciseContexts[0].resumeCalls") > resume_calls
    page.wait_for_function("before => window.exercisePlayedClips > before", arg=played)

    # A resume promise can remain pending. Switching voice off and on must replace it.
    page.locator("#complete-exercise").click()
    page.evaluate(
        """async () => {
            const item = window.exerciseContexts[0];
            item.stuck = true;
            await item.context.suspend();
            item.override = "interrupted";
            window.dispatchEvent(new Event("focus"));
        }"""
    )
    page.locator("#voice-toggle").click()
    expect(page.locator("#voice-toggle")).to_have_attribute("aria-pressed", "false")
    played = page.evaluate("window.exercisePlayedClips")
    requested.clear()
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.clock.run_for(1000)
    assert page.evaluate("window.exercisePlayedClips") == played
    page.locator("#voice-toggle").click()
    page.wait_for_function(
        "window.exerciseContexts.length === 2 && window.exerciseContexts[1].context.state === 'running'"
    )
    page.wait_for_function("before => window.exercisePlayedClips > before", arg=played)
    assert requested == []

    # Closing the old context is another recoverable browser lifecycle event.
    page.evaluate("window.exerciseContexts.at(-1).context.close()")
    page.evaluate("window.dispatchEvent(new Event('pageshow'))")
    page.locator("#feedback-title").click()
    page.wait_for_function(
        "window.exerciseContexts.length >= 3 && window.exerciseContexts.at(-1).context.state === 'running'"
    )
    assert errors == []


def finish_daily_muscle(page, name):
    page.locator("#start-button").click()
    for index in range(6):
        expect(page.locator("#exercise-position")).to_have_text(f"{index + 1} / 7")
        page.locator("#skip-exercise-button").click()
    expect(page.locator("#exercise-name")).to_contain_text(name)
    page.locator("#complete-exercise").click()
    page.locator('[value="+"]').click()
    page.locator("#done-button").click()


@pytest.mark.e2e
def test_triceps_is_automatic_and_staggers_muscles_with_exact_guide(exercise_page):
    page = exercise_page
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("http://localhost/exercises/")
    triceps = page.locator('[data-exercise="band_triceps_pushdown"]')
    expect(page.locator("#plan-list")).not_to_contain_text("候选动作")
    expect(page.get_by_role("button", name="启用候选动作")).to_have_count(0)
    expect(page.get_by_role("button", name="暂停计划")).to_have_count(0)
    expect(triceps).to_contain_text("顺延")
    expect(triceps.get_by_role("button", name="开始引导")).to_have_count(0)
    expect(page.locator('[data-due="true"]')).to_have_count(7)
    finish_daily_muscle(page, "坐姿弹力带弯举")
    expect(triceps).to_have_attribute("data-due", "false")
    page.reload()
    expect(triceps).to_have_attribute("data-due", "false")

    page.clock.set_system_time(datetime(2026, 2, 2, 12, tzinfo=timezone.utc))
    page.reload()
    expect(triceps).to_have_attribute("data-due", "true")
    expect(triceps).to_contain_text("每侧 1 组 × 8 次")
    expect(triceps).not_to_contain_text("确认更高阻力")
    page.locator("#start-button").click()
    for index in range(6):
        expect(page.locator("#exercise-position")).to_have_text(f"{index + 1} / 7")
        page.locator("#skip-exercise-button").click()
    expect(page.locator("#exercise-name")).to_contain_text("坐姿单臂弹力带下压")
    page.clock.run_for(8100)
    expect(page.locator("#step-instruction")).to_have_text("左侧 · 伸肘向下压")
    page.clock.run_for(2000)
    expect(page.locator("#step-instruction")).to_have_text("左侧 · 缓慢回到起始位置")
    page.clock.run_for(72000)
    expect(page.locator("#feedback-view")).to_be_visible()
    expect(page.locator("#feedback-choices button")).to_have_count(2)
    page.locator('[value="+"]').click()
    page.locator("#done-button").click()
    expect(triceps).to_contain_text("进阶进度 1 / 3")
    expect(triceps).to_contain_text("下次")
    page.clock.set_system_time(datetime(2026, 2, 3, 12, tzinfo=timezone.utc))
    page.reload()
    expect(triceps).to_have_attribute("data-due", "false")
    expect(triceps.locator("button")).to_have_count(0)
    expect(page.locator("#start-button")).to_contain_text("6 个动作")
    page.locator("#history-button").click()
    expect(page.locator("#history-content")).not_to_contain_text("待确认")
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    assert errors == []


@pytest.mark.e2e
def test_v7_pending_recovery_and_feedback_pauses_no_longer_block_training(exercise_page):
    page = exercise_page
    dialogs = []

    def dismiss_dialog(dialog):
        dialogs.append(dialog.message)
        dialog.dismiss()

    page.on("dialog", dismiss_dialog)
    page.add_init_script("""(() => {
        const key = "fengdock.exercises.v1";
        if (localStorage.getItem(key)) return;
        const sessions = ["2026-01-23", "2026-01-26"].map((day, slot) => {
            const timestamp = day + "T12:00:00.000Z";
            return {id: day, timestamp, records: [{
                id: day, timestamp, day, exercise_id: "band_triceps_pushdown",
                completed: true, attempted: true, intervalMet: true, eligible: true, feedback: "+", epoch: 0,
                level: 1, prescribed_dose: {level: 1, sets: 1, reps: 8, weeklySets: 2, daysPerWeek: 2, slot}
            }]};
        });
        localStorage.setItem(key, JSON.stringify({
            version: 7, voiceEnabled: false, sessions,
            exercises: {
                glute_bridge: {status: "paused", level: 3, reps: 12, lastChange: {type: "paused"}},
                band_triceps_pushdown: {positiveStreak: 2}
            }
        }));
    })();""")
    page.goto("http://localhost/exercises/")
    bridge = page.locator('[data-exercise="glute_bridge"]')
    triceps = page.locator('[data-exercise="band_triceps_pushdown"]')
    expect(bridge).to_have_attribute("data-due", "true")
    expect(bridge.locator(".level-chip")).to_have_text("L3")
    expect(bridge).not_to_contain_text("暂停")
    expect(triceps).to_have_attribute("data-due", "true")
    expect(triceps).to_contain_text("进阶进度 2 / 3")
    expect(triceps.locator("button")).to_have_count(0)
    expect(page.locator("#plan-list")).not_to_contain_text("恢复")
    page.reload()
    finish_daily_muscle(page, "坐姿单臂弹力带下压")
    expect(triceps.locator(".level-chip")).to_have_text("L2")
    assert not dialogs
    expect(triceps).to_contain_text("每侧 2 组 × 8 次")
    page.locator("#history-button").click()
    page.get_by_role("button", name="撤销反馈").first.click()
    expect(page.locator("#history-content")).to_contain_text("反馈已撤销")
    page.locator("#close-history").click()
    expect(triceps.locator(".level-chip")).to_have_text("L1")


@pytest.mark.e2e
def test_concurrent_muscle_workouts_cannot_save_twice(exercise_page):
    page = exercise_page
    page.goto("http://localhost/exercises/")
    page.locator("#voice-toggle").click()
    page.locator("#start-button").click()
    for index in range(6):
        expect(page.locator("#exercise-position")).to_have_text(f"{index + 1} / 7")
        page.locator("#skip-exercise-button").click()
    expect(page.locator("#exercise-name")).to_contain_text("坐姿弹力带弯举")

    other = page.context.new_page()
    try:
        def serve(route):
            response = client.get(route.request.url.removeprefix("http://localhost"))
            route.fulfill(status=response.status_code,
                          content_type=response.headers.get("content-type", "text/plain"), body=response.content)
        other.route("http://localhost/**", serve)
        other.clock.install(time=datetime(2026, 2, 1, 12, tzinfo=timezone.utc))
        other.goto("http://localhost/exercises/")
        finish_daily_muscle(other, "坐姿弹力带弯举")
        expect(page.locator("#home-view")).to_be_visible()
        expect(page.locator('[data-exercise="band_curl"]')).to_have_attribute("data-due", "false")
        records = page.evaluate('JSON.parse(localStorage.getItem("fengdock.exercises.v1")).sessions.flatMap(s => s.records)')
        assert len([record for record in records if record["exercise_id"] == "band_curl"]) == 1
    finally:
        other.close()


@pytest.mark.e2e
def test_v6_disabled_exercises_migrate_into_automatic_schedule(exercise_page):
    page = exercise_page
    page.add_init_script("""(() => {
        if (localStorage.getItem("fengdock.exercises.v1")) return;
        localStorage.setItem("fengdock.exercises.v1", JSON.stringify({
            version: 6,
            exercises: {
                band_curl: {status: "paused", lastChange: {type: "manualPause", before: {status: "active"}}},
                band_triceps_pushdown: {enabled: false, level: 4, reps: 10}
            },
            sessions: []
        }));
    })();""")
    page.goto("http://localhost/exercises/")
    expect(page.get_by_role("button", name="启用候选动作")).to_have_count(0)
    expect(page.get_by_role("button", name="暂停计划")).to_have_count(0)
    expect(page.get_by_role("button", name="恢复动作")).to_have_count(0)
    expect(page.locator('[data-exercise="band_curl"]')).to_have_attribute("data-due", "true")
    triceps = page.locator('[data-exercise="band_triceps_pushdown"]')
    expect(triceps.locator(".level-chip")).to_have_text("L4")
    expect(triceps).to_contain_text("每侧 1 组 × 10 次")
    finish_daily_muscle(page, "坐姿弹力带弯举")
    page.clock.set_system_time(datetime(2026, 2, 2, 12, tzinfo=timezone.utc))
    page.reload()
    expect(triceps).to_have_attribute("data-due", "true")
    expect(triceps.locator("button")).to_have_count(0)
    assert page.evaluate('JSON.parse(localStorage.getItem("fengdock.exercises.v1")).version') == 8
    assert page.evaluate('!("enabled" in JSON.parse(localStorage.getItem("fengdock.exercises.v1")).exercises.band_triceps_pushdown)')


@pytest.mark.e2e
def test_rehab_skips_are_allowed_and_only_one_daily_receipt_leaves_the_browser(exercise_page):
    page = exercise_page
    requests = []

    def sync(route):
        assert route.request.method == "POST"
        data = route.request.post_data_json
        requests.append(data)
        route.fulfill(json={**data, "daily_status": "completed"})

    page.route("**/exercises/api/completions", sync)
    page.goto("http://localhost/exercises/")
    page.locator("#voice-toggle").click()
    page.locator("#start-button").click()
    page.locator("#skip-exercise-button").click()
    expect(page.locator("#exercise-name")).to_contain_text("Glute Bridge")
    page.locator("#complete-exercise").click()
    page.locator('[value="+"]').click()
    expect(page.locator("#exercise-name")).to_contain_text("Supine March")
    assert requests == []
    page.locator("#exit-workout").click()
    page.locator("#confirm-exit").click()
    expect(page.locator("#daily-sync")).to_contain_text("Daily 已勾选")
    page.locator('[data-exercise="seated_cat_cow"]').get_by_role("button", name="已完成", exact=True).click()
    page.locator('[value="+"]').click()
    expect(page.locator("#summary-sync")).to_contain_text("Daily 已勾选")
    page.reload()
    expect(page.locator("#daily-sync")).to_contain_text("Daily 已勾选")
    assert requests == [{"day": "2026-02-01", "routine": "back_rehab", "completed": True}]


@pytest.mark.e2e
def test_rehab_outbox_preserves_toronto_day_through_offline_reload(exercise_page):
    page = exercise_page
    requests = []

    def sync(route):
        data = route.request.post_data_json
        requests.append(data)
        if len(requests) == 1:
            route.abort()
        else:
            route.fulfill(json={**data, "daily_status": "past_date"})

    page.route("**/exercises/api/completions", sync)
    page.clock.set_system_time(datetime(2026, 2, 2, 2, tzinfo=timezone.utc))
    page.goto("http://localhost/exercises/")
    page.locator("#voice-toggle").click()
    page.locator('[data-exercise="glute_bridge"]').get_by_role("button", name="已完成", exact=True).click()
    with page.expect_event("requestfailed", predicate=lambda request: request.url.endswith("/exercises/api/completions")):
        page.locator('[value="+"]').click()
    expect(page.locator("#summary-sync")).to_contain_text("等待自动同步")
    page.clock.set_system_time(datetime(2026, 2, 2, 12, tzinfo=timezone.utc))
    page.reload()
    page.wait_for_function('JSON.parse(localStorage.getItem("fengdock.exercises.v1")).pendingRehabDays.length === 0')
    expect(page.locator("#daily-sync")).to_be_hidden()
    assert requests == [{"day": "2026-02-01", "routine": "back_rehab", "completed": True}] * 2


@pytest.mark.e2e
def test_skipping_every_exercise_does_not_sync(exercise_page):
    page = exercise_page
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    page.goto("http://localhost/exercises/")
    page.locator("#voice-toggle").click()
    page.locator("#start-button").click()
    count = int(page.locator("#exercise-position").inner_text().split("/")[-1])
    for index in range(count):
        expect(page.locator("#exercise-position")).to_have_text(f"{index + 1} / {count}")
        page.locator("#skip-exercise-button").click()
    expect(page.locator("#summary-view")).to_be_visible()
    assert not any(url.endswith("/exercises/api/completions") for url in requests)
    assert not page.evaluate('JSON.parse(localStorage.getItem("fengdock.exercises.v1")).pendingRehabDays')
