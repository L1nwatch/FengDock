import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync, existsSync } from "node:fs";
import { EXERCISES, GROUPS, ARCHIVED_EXERCISES } from "../static/exercises/config.mjs";
import {
  addDays, latestFeedback, migrateStore, replaceFeedback, resumeExercise,
  saveTraining, schedule, setsForSlot, undoFeedback, updateResistance,
  confirmRecovery, pendingRecovery, dayKey, eligibleStreak,
} from "../static/exercises/training.mjs";
import { buildSteps } from "../static/exercises/guide.mjs";

const exercises = Object.fromEntries(EXERCISES.map((exercise) => [exercise.id, exercise]));
const originalExercises = EXERCISES.filter((exercise) => exercise.id !== "band_triceps_pushdown");
const start = new Date(2026, 1, 1, 12);
const hour = 3_600_000;
let serial = 0;

function singleMuscleStore(id = "band_curl") {
  const store = migrateStore({}, start);
  for (const exercise of EXERCISES.filter((item) => item.group === "muscle" && item.id !== id)) {
    store.exercises[exercise.id].status = "paused";
  }
  return store;
}

function submit(store, exercise, time, feedback = "+", options = {}) {
  const id = String(++serial);
  const { dose } = schedule(store, exercise, time);
  const result = saveTraining(store, exercise.id, {
    id, sessionId: id, startedAt: time.toISOString(), dose, feedback,
    attempted: true, completed: true, ...options,
  }, time);
  return { id, result };
}

function positiveRun(store, exercise, date) {
  let last;
  for (let count = 0; count < GROUPS[exercise.group].positiveTarget; count += 1) {
    const plan = schedule(store, exercise, date);
    const time = plan.due ? date : plan.next;
    last = submit(store, exercise, time).result;
    date = addDays(time, 1);
  }
  return { date, change: last };
}

test("all listed exercises participate automatically with one muscle per day", () => {
  const store = migrateStore({}, start);
  assert.deepEqual(originalExercises.map(({ id, group }) => [id, group]), [
    ["seated_cat_cow", "back"], ["glute_bridge", "back"], ["supine_march", "back"],
    ["shoulder_rolls", "shoulder"], ["serratus_punch", "shoulder"], ["wall_slide", "shoulder"],
    ["band_curl", "muscle"],
  ]);
  assert.deepEqual(originalExercises.map(({ id }) => {
    const { reps, holdSeconds, sets, daysPerWeek } = store.exercises[id];
    return [reps, holdSeconds, sets, daysPerWeek];
  }), [
    [8, 0, 1, 7], [10, 2, 1, 7], [8, 2, 1, 7], [5, 0, 1, 7],
    [8, 0, 1, 7], [8, 0, 1, 7], [8, 0, 2, 2],
  ]);
  for (const exercise of originalExercises) assert.equal(schedule(store, exercise, start).due, true);
  assert.equal(schedule(store, exercises.band_triceps_pushdown, start).deferred, true);
  assert.ok(EXERCISES.every(({ id }) => !("enabled" in store.exercises[id])));
  const { dose } = schedule(store, exercises.band_curl, start);
  assert.deepEqual([dose.sets, dose.reps], [2, 8]);
});

test("legacy migration retains stored records, feedback, doses, levels and review flags", () => {
  const records = Object.keys(ARCHIVED_EXERCISES).map((exercise_id, index) => ({
    exercise_id, level: index + 1, feedback: index % 2 ? "good" : "bad",
    completed: true, prescribed_dose: { holdSeconds: 22.5, repsPerSide: 5 },
  }));
  const previous = { version: 2, voiceEnabled: false,
    levels: { high_incline_push_up: 6 }, manualReviews: { high_incline_push_up: true },
    sessions: [{ id: "old", timestamp: start.toISOString(), records }],
  };
  const migrated = migrateStore(previous);
  assert.equal(migrated.version, 7);
  assert.equal(migrated.voiceEnabled, false);
  assert.deepEqual(migrated.sessions, previous.sessions);
  assert.deepEqual(migrated.levels, previous.levels);
  assert.deepEqual(migrated.manualReviews, previous.manualReviews);
  assert.equal(migrated.archived.high_incline_push_up.status, "archived");
  assert.equal(migrated.archived.high_incline_push_up.level, 6);
  assert.equal(migrated.exercises.seated_cat_cow.level, 1);
});

test("all seven can progress past L100 with no changes to their configured bounds", () => {
  for (const exercise of originalExercises) {
    const store = singleMuscleStore();
    const state = store.exercises[exercise.id];
    state.level = 100;
    const { change } = positiveRun(store, exercise, start);
    assert.deepEqual(change.fields, ["reps"], exercise.id);
    assert.equal(state.level, 101, exercise.id);
    assert.equal(state.positiveStreak, 0);
    assert.deepEqual(change.before.reps, exercise.initial.reps);
    assert.equal(change.after.reps, exercise.initial.reps + 1);
    for (const other of EXERCISES.filter(({ id }) => id !== exercise.id)) {
      assert.equal(store.exercises[other.id].level, 1);
    }
  }
});

test("positive feedback advances the plan directly and still requires eligible intervals", () => {
  const store = singleMuscleStore();
  const exercise = exercises.seated_cat_cow;
  const yesterdayNight = new Date(2026, 1, 1, 23);
  submit(store, exercise, yesterdayNight);
  let date = new Date(2026, 1, 2, 7);
  submit(store, exercise, date);
  assert.equal(latestFeedback(store, exercise.id).eligible, false);
  for (let day = 0; day < 6; day += 1) {
    date = addDays(date, 1);
    assert.equal(submit(store, exercise, date).result, null);
  }
  assert.equal(store.exercises[exercise.id].level, 1);
  const { result } = submit(store, exercise, addDays(date, 1));
  assert.equal(result.type, "up");
  assert.equal(store.exercises[exercise.id].level, 2);
  assert.equal(latestFeedback(store, exercise.id).recovery, undefined);
});

test("skipping preserves the streak and a single negative pauses without changing the dose", () => {
  const store = singleMuscleStore();
  const exercise = exercises.glute_bridge;
  submit(store, exercise, start);
  const second = addDays(start, 1);
  submit(store, exercise, second, null, { attempted: false, completed: false });
  assert.equal(schedule(store, exercise, second).due, true);
  assert.equal(store.exercises[exercise.id].positiveStreak, 1);
  const { result } = submit(store, exercise, second, "-");
  assert.deepEqual(result.fields, []);
  assert.equal(result.type, "paused");
  assert.equal(store.exercises[exercise.id].positiveStreak, 0);
  assert.equal(result.after.holdSeconds, result.before.holdSeconds);
  assert.equal(result.after.level, result.before.level);
  const third = addDays(second, 1);
  assert.equal(schedule(store, exercise, third).due, false);
  resumeExercise(store, exercise.id, third);
  assert.equal(schedule(store, exercise, third).due, true);
});

test("bridge and march individually increase hold, then sets, then maintain", () => {
  for (const exercise of [exercises.glute_bridge, exercises.supine_march]) {
    const store = singleMuscleStore();
    const state = store.exercises[exercise.id];
    state.reps = exercise.progression[0].max;
    let date = start;
    for (const expected of [3, 4, 5]) {
      const run = positiveRun(store, exercise, date);
      date = run.date;
      assert.deepEqual(run.change.fields, ["holdSeconds"]);
      assert.equal(state.holdSeconds, expected);
      assert.equal(state.sets, 1);
    }
    const run = positiveRun(store, exercise, date);
    assert.deepEqual(run.change.fields, ["sets"]);
    assert.equal(state.sets, 2);
    assert.equal(state.status, "maintenance");
    const last = positiveRun(store, exercise, run.date);
    assert.equal(last.change, null);
    assert.equal(state.level, 5);
    assert.equal(state.status, "maintenance");
  }
});

test("older trials retain their time and history without gating formal curl sessions", () => {
  const exercise = exercises.band_curl;
  const oldRecord = {
    id: "old-trial", exercise_id: exercise.id, timestamp: start.toISOString(),
    prescribed_dose: { trial: true, reps: 3, sets: 1 }, attempted: true, completed: true, feedback: "+",
  };
  const store = migrateStore({ version: 4, sessions: [{ records: [oldRecord] }] });
  store.exercises.band_triceps_pushdown.status = "paused";
  const twoDays = new Date(+start + 48 * hour);
  assert.equal(schedule(store, exercise, new Date(+twoDays - 1)).due, false);
  const { due, dose } = schedule(store, exercise, twoDays);
  assert.equal(due, true);
  assert.deepEqual([dose.sets, dose.reps, dose.resistanceLevel], [2, 8, 1]);
  assert.equal(dose.trial, undefined);
  assert.equal(latestFeedback(store, exercise.id), oldRecord);
});

test("curl allocates weekly sets across training days, honors delays and increases resistance only on confirmation", () => {
  const store = singleMuscleStore();
  const exercise = exercises.band_curl;
  const state = store.exercises[exercise.id];
  Object.assign(state, { reps: 14 });
  let date = start;
  for (const expected of [5, 6]) {
    const run = positiveRun(store, exercise, date);
    date = run.date;
    assert.deepEqual(run.change.fields, ["weeklySets"]);
    assert.equal(state.weeklySets, expected);
  }
  const frequency = positiveRun(store, exercise, date);
  assert.deepEqual(frequency.change.fields, ["daysPerWeek"]);
  assert.equal(state.daysPerWeek, 3);
  assert.equal(state.weeklySets, 6);
  assert.deepEqual([0, 1, 2].map((slot) => setsForSlot(state, slot)), [2, 2, 2]);
  date = frequency.date;

  for (const expected of [7, 8, 9, 10]) {
    const run = positiveRun(store, exercise, date);
    date = run.date;
    assert.equal(state.weeklySets, expected);
  }
  assert.deepEqual([0, 1, 2].map((slot) => setsForSlot(state, slot)), [4, 3, 3]);
  const lastRecord = latestFeedback(store, exercise.id);
  const next = schedule(store, exercise, date);
  assert.ok(+next.next - Date.parse(lastRecord.timestamp) >= 48 * hour);
  const delayed = addDays(next.next, 8);
  assert.equal(schedule(store, exercise, delayed).due, true);
  const run = positiveRun(store, exercise, delayed);
  assert.equal(run.change.type, "resistanceReady");
  assert.equal(state.resistanceLevel, 1);
  assert.equal(state.reps, 14);
  const increased = updateResistance(store, "蓝色型号 B · 短握距", run.date);
  assert.equal(increased.type, "resistance");
  assert.equal(state.resistanceLevel, 2);
  assert.equal(state.reps, 8);
  assert.equal(state.daysPerWeek, 3);
  assert.equal(state.weeklySets, 10);
});

test("no higher resistance uses bounded eccentric tempo and maintains the existing resistance", () => {
  const store = singleMuscleStore();
  const exercise = exercises.band_curl;
  const state = store.exercises[exercise.id];
  Object.assign(state, { reps: 14, daysPerWeek: 3, weeklySets: 10, level: 8 });
  assert.throws(() => updateResistance(store, "蓝色", start), /完成进阶/);
  const eligible = positiveRun(store, exercise, start);
  const fallback = updateResistance(store, null, eligible.date);
  assert.deepEqual(fallback.fields, ["tempoSeconds"]);
  assert.equal(state.tempoSeconds, 5);
  const next = positiveRun(store, exercise, eligible.date);
  assert.deepEqual(next.change.fields, ["tempoSeconds"]);
  const cap = positiveRun(store, exercise, next.date);
  assert.equal(state.status, "maintenance");
  assert.equal(state.resistanceLevel, 1);
  assert.equal(state.tempoSeconds, 6);
  assert.equal(state.reps, 14);
  assert.ok(cap.change);
});

test("daily crossover, reload and correction retain the historical prescription", () => {
  let store = singleMuscleStore();
  const exercise = exercises.seated_cat_cow;
  const { date } = positiveRun(store, exercise, start);
  const id = latestFeedback(store, exercise.id).id;
  assert.equal(schedule(store, exercise, addDays(date, -1)).due, false);
  store = migrateStore(JSON.parse(JSON.stringify(store)));
  assert.equal(store.exercises[exercise.id].reps, 9);
  assert.equal(schedule(store, exercise, date).due, true);
  undoFeedback(store, exercise.id, id, date);
  assert.equal(store.exercises[exercise.id].positiveStreak, 6);
  assert.equal(store.exercises[exercise.id].reps, 8);
  replaceFeedback(store, exercise.id, id, "-", date);
  const record = latestFeedback(store, exercise.id);
  assert.equal(record.prescribed_dose.reps, 8);
  assert.equal(record.feedbackRevisions[0].feedback, "+");
  assert.equal(record.feedback, "-");
  assert.equal(store.exercises[exercise.id].positiveStreak, 0);
  assert.equal(store.exercises[exercise.id].status, "paused");
  assert.deepEqual(store.changes.map(({ type }) => type), ["up", "undo", "paused"]);
});

test("timed steps honor bilateral totals, holds and eccentric tempo", () => {
  const store = singleMuscleStore();
  const march = exercises.supine_march;
  const steps = buildSteps(march, schedule(store, march, start).dose);
  assert.equal(steps.filter(({ instruction }) => instruction.endsWith("保持 2 秒")).length, 16);
  assert.deepEqual(steps.slice(1, 5).map(({ audioCue }) => audioCue), ["left", undefined, "lower", "right"]);
  assert.equal(steps.filter(({ phase }) => phase === "switch").length, 0);
  const curl = exercises.band_curl;
  const dose = schedule(store, curl, start).dose;
  const curlSteps = buildSteps(curl, { ...dose, tempoSeconds: 6 });
  assert.equal(curlSteps.filter(({ audioCue, duration }) => audioCue === "lower" && duration === 4).length, 32);
});

test("a retried write is idempotent and a stale plan cannot create a second rating", () => {
  const store = singleMuscleStore();
  const exercise = exercises.wall_slide;
  const input = {
    id: "same", sessionId: "session", startedAt: start.toISOString(),
    dose: schedule(store, exercise, start).dose, completed: true, attempted: true, feedback: "+",
  };
  saveTraining(store, exercise.id, input, start);
  saveTraining(store, exercise.id, input, start);
  assert.throws(() => saveTraining(store, exercise.id, { ...input, id: "stale" }, start), /计划已更新/);
  assert.equal(store.sessions[0].records.length, 1);
  assert.equal(store.exercises[exercise.id].positiveStreak, 1);
});


test("cat and cow are separate six-second phases, each with a reusable recording and countdown", () => {
  const store = singleMuscleStore();
  const exercise = exercises.seated_cat_cow;
  const steps = buildSteps(exercise, schedule(store, exercise, start).dose);
  assert.equal(steps.length, 17);
  assert.equal(steps[0].countDown, true);
  for (let rep = 1; rep <= 8; rep += 1) {
    const phasePair = steps.slice(2 * rep - 1, 2 * rep + 1);
    assert.deepEqual(phasePair.map(({ duration, countDown, audioCue }) => [duration, countDown, audioCue]), [
      [6, true, "cat_cow_cat"], [6, true, "cat_cow_arch"],
    ]);
    for (const phase of phasePair) assert.match(phase.roundLabel, new RegExp(`第 ${rep}/8 次`));
  }
});

test("bilateral work is separated by a timed transition", () => {
  const store = singleMuscleStore();
  for (const id of ["serratus_punch", "wall_slide", "band_curl"]) {
    const exercise = exercises[id];
    const { dose } = schedule(store, exercise, start);
    const steps = buildSteps(exercise, { ...dose, sets: 1 });
    const transition = steps.findIndex(({ phase }) => phase === "switch");
    const [left, right] = exercise.sides;
    assert.ok(transition > 1);
    assert.ok(steps.slice(1, transition).every(({ instruction }) => instruction.startsWith(left.label)));
    assert.ok(steps.slice(transition + 1).every(({ instruction }) => instruction.startsWith(right.label)));
    assert.equal(steps[transition].instruction, `换边 · ${right.label}`);
    assert.equal(steps[transition].countDown, true);
  }
});

test("guide timing migration updates the planned cat-cow without rewriting past doses or streaks", () => {
  const previous = migrateStore();
  previous.version = 3;
  const exercise = exercises.seated_cat_cow;
  previous.exercises[exercise.id].tempoSeconds = 6;
  const { id } = submit(previous, exercise, start);
  const next = migrateStore(previous, addDays(start, 1));
  assert.equal(next.exercises[exercise.id].tempoSeconds, 12);
  assert.equal(next.exercises[exercise.id].positiveStreak, 1);
  assert.equal(next.exercises[exercise.id].level, 1);
  assert.equal(latestFeedback(next, exercise.id).id, id);
  assert.equal(latestFeedback(next, exercise.id).prescribed_dose.tempoSeconds, 6);
  assert.equal(latestFeedback(next, exercise.id).feedback, "+");
  assert.equal(next.changes.at(-1).type, "guideTempo");
  assert.equal(migrateStore(next).changes.length, 1);
  undoFeedback(next, exercise.id, id, addDays(start, 1));
  assert.equal(next.exercises[exercise.id].tempoSeconds, 12);
});


test("wall slides count down each rep and hold steps omit spoken prompts", () => {
  const wall = exercises.wall_slide;
  const reps = buildSteps(wall, wall.initial).filter(({ phase }) => phase === "work");
  assert.equal(reps.length, 16);
  assert.ok(reps.every(({ countDown, duration }) => countDown && duration === 5));
  for (const id of ["glute_bridge", "supine_march", "serratus_punch"]) {
    const exercise = exercises[id];
    const steps = buildSteps(exercise, { ...exercise.initial, holdSeconds: 4 });
    const holds = steps.filter(({ instruction }) => instruction.endsWith("保持 4 秒"));
    assert.ok(holds.length);
    assert.ok(holds.every(({ audioCue, countDown }) => !audioCue && countDown));
  }
});

test("every guided step references a generated clip or intentionally uses only a tone", () => {
  const audio = new URL("../static/exercises/audio/", import.meta.url);
  const manifest = JSON.parse(readFileSync(new URL("manifest.json", audio)));
  const promptPack = JSON.parse(readFileSync(new URL("prompts.json", audio)));
  assert.equal(manifest.model, "gpt-4o-mini-tts");
  assert.deepEqual(Object.keys(manifest.cues), Object.keys(promptPack.cues));
  for (const [id, cue] of Object.entries(manifest.cues)) {
    assert.equal(cue.text, promptPack.cues[id]);
    assert.ok(existsSync(new URL(cue.file, audio)), id);
  }
  for (const exercise of EXERCISES) {
    for (const step of buildSteps(exercise, { ...exercise.initial, sets: 2 })) {
      if (step.audioCue) assert.ok(manifest.cues[step.audioCue], step.audioCue);
    }
  }
});

test("forward and backward shoulder rolls have equal repetition lengths without an extra direction timer", () => {
  const exercise = exercises.shoulder_rolls;
  const steps = buildSteps(exercise, exercise.initial).slice(1);
  assert.equal(steps.length, 10);
  assert.ok(steps.every(({ phase, duration, countDown }) => phase === "work" && duration === 4 && countDown));
  assert.equal(steps[0].audioCue, "forward");
  assert.equal(steps[5].audioCue, "backward");
});

test("serratus countdown spans the full repetition across reaches, holds and returns", () => {
  const exercise = exercises.serratus_punch;
  const steps = buildSteps(exercise, { ...exercise.initial, holdSeconds: 2 }).slice(1, 4);
  assert.deepEqual(steps.map(({ duration, countDown, countDownAfter, countDownTotal }) =>
    [duration, countDown, countDownAfter, countDownTotal]), [[2, true, 4, 6], [2, true, 2, 6], [2, true, 0, 6]]);
});

test("biceps side changes last ten seconds independently of the rest between sets", () => {
  const exercise = exercises.band_curl;
  const steps = buildSteps(exercise, exercise.initial);
  const switches = steps.filter(({ phase }) => phase === "switch");
  assert.equal(switches.length, 2);
  assert.ok(switches.every(({ duration, countDown }) => duration === 10 && countDown));
  assert.ok(steps.filter(({ phase }) => phase === "rest").every(({ duration }) => duration === 15));
});

const triceps = exercises.band_triceps_pushdown;
const curl = exercises.band_curl;
function tricepsStore() {
  return singleMuscleStore(triceps.id);
}
function recoveredSubmit(store, time, readyToProgress = true) {
  const { id } = submit(store, triceps, time);
  assert.equal(store.exercises[triceps.id].status === "paused", false);
  const recoveredAt = addDays(time, 1);
  const change = confirmRecovery(store, triceps.id, id, { outcome: "ok", readyToProgress }, recoveredAt);
  return { id, change, date: schedule(store, triceps, recoveredAt).next };
}

test("triceps needs no activation record and automatically follows the first curl", () => {
  const store = migrateStore({}, start);
  const state = store.exercises[triceps.id];
  assert.equal(EXERCISES.length, 8);
  assert.equal("enabled" in state, false);
  assert.equal("activationConfirmation" in state, false);
  assert.equal(state.level, 1);
  assert.equal(state.weeklySets, 2);
  assert.equal(schedule(store, triceps, start).deferred, true);
  submit(store, curl, start);
  assert.equal(schedule(store, triceps, addDays(start, 1)).due, true);
  assert.deepEqual(store.changes, []);
});

test("triceps L1 and L2 preserve full-side ordering, exact timing and custom return cues", () => {
  for (const [sets, total, switches, rests] of [[1, 82, 1, 0], [2, 171, 2, 1]]) {
    const steps = buildSteps(triceps, { ...triceps.initial, sets });
    assert.equal(steps.reduce((sum, step) => sum + step.duration, 0), total);
    assert.equal(steps.filter(({ phase }) => phase === "switch").length, switches);
    assert.equal(steps.filter(({ phase }) => phase === "rest").length, rests);
    assert.equal(steps.at(-1).phase, "work");
    assert.equal(steps[0].audioCue, "band_triceps_pushdown_prepare");
    assert.equal(steps[1].audioCue, "left");
    assert.equal(steps[2].audioCue, "slowly_return");
    assert.equal(steps[3].audioCue, "press_down");
    assert.equal(steps.filter(({ audioCue }) => audioCue === "slowly_return").length, sets * 16);
    assert.ok(steps.every(({ audioCue }) => audioCue !== "lower"));
    const switchIndex = steps.findIndex(({ phase }) => phase === "switch");
    assert.equal(switchIndex, 17);
    assert.equal(steps[switchIndex + 1].audioCue, "right");
    assert.ok(steps.filter(({ phase }) => ["switch", "rest", "prepare"].includes(phase)).every(({ countDown }) => countDown));
  }
  assert.equal(buildSteps(curl, curl.initial)[2].audioCue, "lower");
});

test("triceps requires next-day recovery and readiness before doubling L1 volume", () => {
  const store = tricepsStore();
  let date = start;
  for (let count = 0; count < 2; count += 1) date = recoveredSubmit(store, date).date;
  const { id } = submit(store, triceps, date);
  assert.equal(store.exercises[triceps.id].level, 1);
  assert.equal(eligibleStreak(store, triceps.id), 3);
  assert.equal(schedule(store, triceps, addDays(date, 5)).due, false);
  assert.throws(() => confirmRecovery(store, triceps.id, id, { outcome: "ok", readyToProgress: true }, date), /次日/);
  confirmRecovery(store, triceps.id, id, { outcome: "ok", readyToProgress: false }, addDays(date, 1));
  assert.equal(store.exercises[triceps.id].level, 1);
  assert.equal(store.exercises[triceps.id].weeklySets, 2);
  const result = recoveredSubmit(store, schedule(store, triceps, addDays(date, 5)).next);
  assert.equal(result.change.type, "up");
  assert.equal(store.exercises[triceps.id].level, 2);
  assert.equal(store.exercises[triceps.id].weeklySets, 4);
  assert.equal(store.exercises[triceps.id].positiveStreak, 0);
  assert.throws(() => confirmRecovery(store, triceps.id, id, { outcome: "ok" }, result.date), /最新/);
});

test("triceps progresses independently through L10 then maintains fixed frequency and resistance", () => {
  const store = tricepsStore();
  let date = start;
  const expected = [[2,8],[4,8],[4,9],[4,10],[4,11],[4,12],[4,13],[4,14],[5,14],[6,14]];
  for (let level = 1; level <= 10; level += 1) {
    const state = store.exercises[triceps.id];
    assert.deepEqual([state.weeklySets, state.reps], expected[level - 1]);
    assert.equal(state.level, level);
    if (level === 9) assert.deepEqual([setsForSlot(state, 0), setsForSlot(state, 1)], [3,2]);
    for (let count = 0; count < 3; count += 1) date = recoveredSubmit(store, date).date;
    assert.equal(state.daysPerWeek, 2);
    assert.equal(state.resistanceLevel, 1);
  }
  const state = store.exercises[triceps.id];
  assert.equal(state.level, 10);
  assert.equal(state.status, "maintenance");
  assert.equal(state.resistanceReady, false);
  assert.equal(store.exercises[curl.id].level, 1);
  assert.equal(store.exercises[curl.id].reps, 8);
});

test("worsened triceps recovery pauses only that exercise and cannot be erased by undoing its rating", () => {
  const store = tricepsStore();
  const { id } = submit(store, triceps, start);
  confirmRecovery(store, triceps.id, id, { outcome: "worse" }, addDays(start, 1));
  assert.equal(store.exercises[triceps.id].status, "paused");
  assert.equal(store.exercises[triceps.id].positiveStreak, 0);
  assert.equal(store.exercises.glute_bridge.status, "active");
  undoFeedback(store, triceps.id, id, addDays(start, 1));
  assert.equal(store.exercises[triceps.id].status, "paused");
  replaceFeedback(store, triceps.id, id, "+", addDays(start, 1));
  assert.equal(store.exercises[triceps.id].status, "paused");
  assert.equal(pendingRecovery(store, triceps.id).id, id);
});

test("triceps negative, incomplete and skip feedback do not progress, and correction keeps recovery timing", () => {
  let store = tricepsStore();
  submit(store, triceps, start, null, { attempted: false, completed: false });
  assert.equal(schedule(store, triceps, start).due, true);
  assert.equal(pendingRecovery(store, triceps.id), null);
  const { id } = submit(store, triceps, start, "-");
  assert.equal(store.exercises[triceps.id].status, "paused");
  store = migrateStore(JSON.parse(JSON.stringify(store)), addDays(start, 1));
  undoFeedback(store, triceps.id, id, addDays(start, 1));
  replaceFeedback(store, triceps.id, id, "+", addDays(start, 1));
  assert.equal(store.exercises[triceps.id].status, "active");
  assert.equal(pendingRecovery(store, triceps.id).timestamp, start.toISOString());
  confirmRecovery(store, triceps.id, id, { outcome: "ok" }, addDays(start, 1));
  const date = schedule(store, triceps, addDays(start, 1)).next;
  assert.ok(+date - +start >= 48 * hour);
  recoveredSubmit(store, date);
  const next = schedule(store, triceps, addDays(date, 1)).next;
  const incomplete = submit(store, triceps, next, "+", { completed: false });
  confirmRecovery(store, triceps.id, incomplete.id, { outcome: "ok", readyToProgress: true }, addDays(next, 1));
  assert.equal(store.exercises[triceps.id].level, 1);
});

test("undoing a triceps progression restores its exact dose and history corrections do not consume another day", () => {
  const store = tricepsStore();
  let date = start;
  for (let count = 0; count < 2; count += 1) date = recoveredSubmit(store, date).date;
  const result = recoveredSubmit(store, date);
  const record = latestFeedback(store, triceps.id);
  assert.equal(store.exercises[triceps.id].level, 2);
  undoFeedback(store, triceps.id, result.id, addDays(date, 1));
  assert.equal(store.exercises[triceps.id].level, 1);
  assert.equal(store.exercises[triceps.id].weeklySets, 2);
  replaceFeedback(store, triceps.id, result.id, "+", addDays(date, 1));
  assert.equal(store.exercises[triceps.id].level, 1);
  assert.equal(record.prescribed_dose.level, 1);
  assert.equal(record.prescribed_dose.weeklySets, 2);
  assert.equal(record.feedbackRevisions.length, 1);
  confirmRecovery(store, triceps.id, result.id, { outcome: "ok", readyToProgress: true }, addDays(date, 1));
  assert.equal(store.exercises[triceps.id].level, 2);
  assert.equal(store.sessions.flatMap(session => session.records).length, 3);
});

test("muscle conflicts defer without records or slot changes, and anchor the next plan to actual training", () => {
  let store = migrateStore({}, start);
  const before = JSON.stringify(store);
  assert.equal(schedule(store, curl, start).due, true);
  assert.equal(schedule(store, triceps, start).deferred, true);
  assert.equal(schedule(store, triceps, start).dose.slot, 0);
  assert.equal(JSON.stringify(store), before);
  const { id } = submit(store, curl, start);
  undoFeedback(store, curl.id, id, start);
  assert.equal(schedule(store, triceps, start).due, false);
  store = migrateStore(JSON.parse(JSON.stringify(store)), addDays(start, 1));
  const tomorrow = addDays(start, 1);
  assert.equal(schedule(store, triceps, tomorrow).due, true);
  assert.equal(schedule(store, curl, tomorrow).due, false);
  const trained = addDays(start, 2);
  assert.equal(schedule(store, triceps, trained).due, true);
  const { id: tricepsId } = submit(store, triceps, trained);
  confirmRecovery(store, triceps.id, tricepsId, { outcome: "ok" }, addDays(trained, 1));
  const next = schedule(store, triceps, addDays(trained, 1));
  assert.equal(+next.next, +addDays(trained, 3));
  assert.equal(next.dose.slot, 1);
  assert.equal(store.sessions.flatMap(session => session.records).length, 2);
});

test("an earlier overdue triceps wins over curl, even when curl advances to three weekly days", () => {
  const store = tricepsStore();
  resumeExercise(store, curl.id, addDays(start, 1));
  store.exercises[curl.id].availableSince = addDays(start, 1).toISOString();
  store.exercises[curl.id].daysPerWeek = 3;
  const time = addDays(start, 3);
  assert.equal(schedule(store, triceps, time).due, true);
  assert.equal(schedule(store, curl, time).deferred, true);
  recoveredSubmit(store, time);
  const nextDay = addDays(time, 1);
  assert.equal(schedule(store, curl, nextDay).due, true);
  submit(store, curl, nextDay);
  assert.equal(schedule(store, curl, nextDay).due, false);
});

test("muscle save validation rejects conflicting, stale, cross-day and duplicate plans", () => {
  const store = migrateStore({}, start);
  const input = exercise => ({ id: String(++serial), sessionId: String(serial), startedAt: start.toISOString(),
    attempted: true, completed: true, feedback: "+", dose: schedule(store, exercise, start).dose });
  const stale = input(triceps);
  assert.throws(() => saveTraining(store, triceps.id, stale, start), /计划已更新/);
  const first = input(curl);
  saveTraining(store, curl.id, first, start);
  const reloaded = migrateStore(JSON.parse(JSON.stringify(store)), start);
  saveTraining(reloaded, curl.id, first, start);
  assert.throws(() => saveTraining(reloaded, triceps.id, stale, start), /计划已更新/);
  assert.throws(() => saveTraining(reloaded, triceps.id, stale, addDays(start, 1)), /计划已更新/);
  const tomorrow = addDays(start, 1);
  saveTraining(reloaded, triceps.id, { ...stale, dose: schedule(reloaded, triceps, tomorrow).dose }, tomorrow);
  assert.equal(reloaded.sessions.flatMap(session => session.records).length, 2);
});

test("missed training rolls forward without a manual resume or invented workouts", () => {
  const store = tricepsStore();
  recoveredSubmit(store, start);
  const state = store.exercises[triceps.id];
  const before = structuredClone(store);
  assert.equal(schedule(store, triceps, addDays(start, 60)).due, true);
  assert.equal(state.level, 1);
  assert.equal(state.positiveStreak, 1);
  assert.deepEqual(store, before);
});

test("v5 migration preserves independent curl state, records, undo data and app storage key", () => {
  const previous = migrateStore({}, start);
  previous.version = 5;
  submit(previous, curl, start);
  delete previous.exercises[triceps.id];
  previous.exercises[curl.id].level = 18;
  previous.exercises[curl.id].weeklySets = 9;
  const before = structuredClone(previous);
  const migrated = migrateStore(previous, addDays(start, 1));
  assert.deepEqual(migrated.exercises[curl.id], before.exercises[curl.id]);
  assert.deepEqual(migrated.undo, before.undo);
  assert.deepEqual(migrated.sessions, before.sessions);
  assert.equal("enabled" in migrated.exercises[triceps.id], false);
  assert.equal(migrated.exercises[triceps.id].level, 1);
  assert.equal(migrateStore(migrated).changes.length, previous.changes.length);
});

test("recovery becomes confirmable after local midnight while muscle recovery still uses elapsed hours", () => {
  const store = tricepsStore();
  const late = new Date(2026, 1, 1, 23, 55);
  const { id } = submit(store, triceps, late);
  const early = new Date(2026, 1, 2, 0, 5);
  assert.notEqual(dayKey(late), dayKey(early));
  confirmRecovery(store, triceps.id, id, { outcome: "ok" }, early);
  assert.equal(schedule(store, triceps, early).due, false);
  assert.equal(schedule(store, triceps, new Date(+late + 48 * hour - 1)).due, false);
  assert.ok(+schedule(store, triceps, early).next - +late >= 48 * hour);
  assert.equal(store.exercises[triceps.id].level, 1);
});

test("an incomplete attempted muscle session uses today's quota without awarding progression", () => {
  const store = migrateStore({}, start);
  submit(store, curl, start, null, { completed: false, attempted: true });
  const loaded = migrateStore(JSON.parse(JSON.stringify(store)), start);
  assert.equal(schedule(loaded, triceps, start).deferred, true);
  assert.equal(loaded.exercises[curl.id].positiveStreak, 0);
  assert.equal(loaded.exercises[curl.id].level, 1);
  assert.equal(schedule(loaded, triceps, addDays(start, 1)).due, true);
});

test("v6 off switches and manual pauses are retired without altering doses, history or undo", () => {
  const previous = migrateStore({}, start);
  previous.version = 6;
  const state = previous.exercises[triceps.id];
  Object.assign(state, { enabled: false, activationConfirmation: { medicalCleared: true }, level: 5, reps: 11 });
  const curlState = previous.exercises[curl.id];
  curlState.status = "paused";
  curlState.lastChange = { type: "manualPause", before: { status: "active" } };
  previous.undo[triceps.id] = { recordId: "old", before: structuredClone(state) };
  const before = structuredClone(previous);
  const store = migrateStore(previous, addDays(start, 1));
  assert.equal(store.version, 7);
  for (const state of [...Object.values(store.exercises), store.undo[triceps.id].before]) {
    assert.equal("enabled" in state, false);
    assert.equal("activationConfirmation" in state, false);
  }
  assert.equal(store.exercises[curl.id].status, "active");
  assert.equal(store.exercises[triceps.id].level, 5);
  assert.equal(store.exercises[triceps.id].reps, 11);
  assert.deepEqual(store.sessions, before.sessions);
  assert.deepEqual(store.changes, before.changes);
  assert.deepEqual(previous, before);
  assert.deepEqual(migrateStore(store), store);
  const feedbackPaused = structuredClone(previous);
  feedbackPaused.exercises[curl.id].lastChange = { type: "paused" };
  assert.equal(migrateStore(feedbackPaused).exercises[curl.id].status, "paused");
});
