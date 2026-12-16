// Keep the outbox in the same local transaction as the session. Never scan old sessions.
const torontoDay = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "America/Toronto", year: "numeric", month: "2-digit", day: "2-digit",
});

export function queueRehab(store, workout, now) {
  const practiced = workout.plan.some(({ exercise }, index) => {
    const result = workout.results[index];
    return exercise.group === "back" && (result.completed || result.completedWorkSteps > 0);
  });
  if (!practiced) return;
  const day = torontoDay.format(now);
  if (store.lastRehabReceipt?.day === day) return;
  store.pendingRehabDays ??= [];
  if (!store.pendingRehabDays.includes(day)) store.pendingRehabDays.unshift(day);
}

export function rehabStatus(store, now) {
  const today = torontoDay.format(now);
  if (store.pendingRehabDays?.includes(today)) return "腰背训练已保存在本机，等待自动同步。";
  const receipt = store.lastRehabReceipt;
  if (receipt?.day === today) {
    return ["completed", "already_completed"].includes(receipt.daily_status)
      ? "今日腰背训练已同步，Daily 已勾选。"
      : "今日腰背训练已同步，未找到唯一可勾选的 Daily。";
  }
  if (store.pendingRehabDays?.length) return "有腰背训练记录等待自动同步。";
  return "";
}

let syncing = false;

export async function syncRehab(days, updateStore) {
  if (syncing) return;
  syncing = true;
  try {
    for (const day of days) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 12000);
      let receipt;
      try {
        const response = await fetch("/exercises/api/completions", {
          method: "POST", credentials: "same-origin", redirect: "error", keepalive: true,
          signal: controller.signal, headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ day, routine: "back_rehab", completed: true }),
        });
        if (!response.ok) return;
        receipt = await response.json();
        if (receipt?.day !== day || receipt.routine !== "back_rehab" || receipt.completed !== true
            || !receipt.daily_status) return;
      } catch {
        // Offline, expired login or an interrupted request. Retry with the original day.
        return;
      } finally {
        clearTimeout(timer);
      }
      await updateStore((next) => {
        if (!next.pendingRehabDays?.includes(day)) return;
        next.pendingRehabDays = next.pendingRehabDays.filter((entry) => entry !== day);
        if (!next.lastRehabReceipt || next.lastRehabReceipt.day < day) {
          next.lastRehabReceipt = { day, daily_status: receipt.daily_status };
        }
      });
    }
  } finally {
    syncing = false;
  }
}
