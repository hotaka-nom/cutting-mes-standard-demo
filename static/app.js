document.querySelectorAll("form").forEach((form) => {
  form.addEventListener("submit", () => {
    form.querySelectorAll("button").forEach((button) => {
      button.disabled = true;
    });
  });
});

const autoRefresh = document.querySelector("[data-auto-refresh]");
if (autoRefresh) {
  const interval = Number(autoRefresh.dataset.autoRefresh || 5000);
  window.setInterval(() => {
    if (!document.hidden) {
      window.location.reload();
    }
  }, interval);
}

const dndMessage = document.getElementById("schedule-dnd-message");
const contextMenu = document.getElementById("schedule-context-menu");
const actionMenu = document.getElementById("schedule-action-menu");
const scheduleReadOnly = document.querySelector("[data-schedule-readonly='true']") !== null;
const scheduleProductSelect = document.getElementById("schedule-product-id");
const scheduleProcessSelect = document.getElementById("schedule-process-id");
const scheduleMachineSelect = document.getElementById("schedule-machine-id");
const scheduleOperatorSelect = document.getElementById("schedule-operator-id");
const scheduleMachineHint = document.getElementById("schedule-machine-hint");
const scheduleEditProcess = document.getElementById("schedule-edit-process");
const operationProductSelect = document.getElementById("operation-product-id");
const operationProcessSelect = document.getElementById("operation-process-id");
const operationUserSelect = document.getElementById("operation-user-id");
const outsourceProductSelect = document.getElementById("outsource-product-id");
const outsourceProcessSelect = document.getElementById("outsource-process-id");
let draggedScheduleId = null;
let draggedMachineId = null;
let contextScheduleId = null;

function snapshotProcessOptions(select) {
  if (!select) return [];
  return Array.from(select.options)
    .filter((option) => option.value)
    .map((option) => ({
      value: option.value,
      label: option.textContent,
      productId: option.dataset.productId || "",
      processMasterId: option.dataset.processMasterId || "",
      status: option.dataset.status || "",
      processNo: option.dataset.processNo || "",
      processName: option.dataset.processName || "",
    }));
}

function rebuildProcessSelect(select, allOptions, productId, placeholderText) {
  if (!select) return;
  select.innerHTML = "";

  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = placeholderText;
  select.appendChild(placeholder);

  const matched = allOptions.filter((item) => String(item.productId) === String(productId));
  matched.forEach((item) => {
    const option = document.createElement("option");
    option.value = item.value;
    option.textContent = item.label;
    option.dataset.productId = item.productId;
    if (item.processMasterId) option.dataset.processMasterId = item.processMasterId;
    if (item.status) option.dataset.status = item.status;
    if (item.processNo) option.dataset.processNo = item.processNo;
    if (item.processName) option.dataset.processName = item.processName;
    select.appendChild(option);
  });

  if (matched.length > 0) {
    select.value = matched[0].value;
  } else {
    select.value = "";
    placeholder.textContent = productId ? "この製品に工程がありません" : placeholderText;
  }
}

function linkedProcessMasterIds(option) {
  return (option?.dataset?.processMasterIds || "")
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
}

function updateOperatorCandidates(operatorSelect, processMasterId, autoSelect = true) {
  if (!operatorSelect) return;
  const options = Array.from(operatorSelect.options).filter((option) => option.value);
  const hasProcessLinks = Boolean(processMasterId) && options.some((option) => linkedProcessMasterIds(option).includes(String(processMasterId)));
  options.forEach((option) => {
    const locked = option.dataset.lockedDisabled === "1";
    const currentOnly = option.dataset.currentOnly === "1";
    const ids = linkedProcessMasterIds(option);
    const visible = currentOnly || !hasProcessLinks || ids.includes(String(processMasterId));
    option.hidden = !visible;
    option.disabled = locked || !visible;
  });
  const selected = operatorSelect.selectedOptions[0];
  if (selected && (selected.hidden || selected.disabled)) {
    operatorSelect.value = "";
  }
  if (autoSelect && !operatorSelect.value) {
    const firstVisible = options.find((option) => !option.hidden && !option.disabled);
    if (firstVisible) operatorSelect.value = firstVisible.value;
  }
}

function snapshotMachineOptions(select) {
  if (!select) return [];
  return Array.from(select.options)
    .filter((option) => option.value)
    .map((option) => ({
      value: option.value,
      label: option.textContent,
      code: option.dataset.machineCode || "",
      selected: option.selected,
    }));
}

async function rebuildScheduleMachineSelect(processId, preferredValue = "", includeMachineId = "") {
  if (!scheduleMachineSelect) return;
  scheduleMachineSelect.innerHTML = "";

  if (!processId) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "工程を先に選択してください";
    scheduleMachineSelect.appendChild(option);
    scheduleMachineSelect.value = "";
    scheduleMachineSelect.disabled = true;
    if (scheduleMachineHint) {
      scheduleMachineHint.textContent = "工程を選択すると、対応マスタに登録された機械だけ表示します。";
      scheduleMachineHint.classList.remove("hidden");
    }
    return;
  }

  const query = includeMachineId ? `?include_machine_id=${encodeURIComponent(includeMachineId)}` : "";
  let machines = [];
  try {
    const response = await fetch(`/api/processes/${encodeURIComponent(processId)}/machines${query}`, { headers: { Accept: "application/json" } });
    if (response.ok) {
      const data = await response.json();
      machines = data.machines || [];
    }
  } catch (_error) {
    machines = [];
  }

  if (machines.length === 0) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "対応機械なし";
    scheduleMachineSelect.appendChild(option);
    scheduleMachineSelect.value = "";
    scheduleMachineSelect.disabled = true;
    if (scheduleMachineHint) {
      scheduleMachineHint.textContent = "この工程に対応する機械が登録されていません。工程-機械対応マスタを確認してください。";
      scheduleMachineHint.classList.remove("hidden");
    }
    return;
  }

  scheduleMachineSelect.disabled = false;
  machines.forEach((machine) => {
    const option = document.createElement("option");
    option.value = machine.machine_id || machine.id;
    option.textContent = `${machine.machine_code} ${machine.machine_name}${machine.is_linked ? "" : "（既存予定の機械）"}`;
    option.dataset.machineCode = machine.machine_code;
    scheduleMachineSelect.appendChild(option);
  });
  scheduleMachineSelect.value = machines.some((machine) => String(machine.machine_id || machine.id) === String(preferredValue))
    ? preferredValue
    : (machines.find((machine) => machine.is_default) || machines[0]).machine_id;
  if (scheduleMachineHint) {
    scheduleMachineHint.textContent = "工程-機械対応マスタに登録された機械だけ選択できます。";
    scheduleMachineHint.classList.remove("hidden");
  }
}

const scheduleProcessOptions = snapshotProcessOptions(scheduleProcessSelect);
function refreshScheduleProcesses() {
  if (!scheduleProductSelect || !scheduleProcessSelect) return;
  rebuildProcessSelect(scheduleProcessSelect, scheduleProcessOptions, scheduleProductSelect.value, "工程を選択");
  const selected = scheduleProcessSelect.selectedOptions[0];
  updateOperatorCandidates(scheduleOperatorSelect, selected?.dataset.processMasterId || "", false);
  rebuildScheduleMachineSelect(selected?.value);
}

if (scheduleProductSelect && scheduleProcessSelect) {
  scheduleProductSelect.addEventListener("change", refreshScheduleProcesses);
  scheduleProcessSelect.addEventListener("change", () => {
    const selected = scheduleProcessSelect.selectedOptions[0];
    updateOperatorCandidates(scheduleOperatorSelect, selected?.dataset.processMasterId || "", false);
    rebuildScheduleMachineSelect(selected?.value);
  });
  refreshScheduleProcesses();
}

if (scheduleEditProcess && scheduleMachineSelect) {
  const currentMachine = scheduleMachineSelect.value;
  updateOperatorCandidates(scheduleOperatorSelect, scheduleEditProcess.dataset.processMasterId || "", false);
  rebuildScheduleMachineSelect(
    scheduleEditProcess.dataset.processId,
    currentMachine,
    scheduleEditProcess.dataset.currentMachineId,
  );
}

const operationProcessOptions = snapshotProcessOptions(operationProcessSelect);
function refreshOperationProcesses() {
  if (!operationProductSelect || !operationProcessSelect) return;
  rebuildProcessSelect(operationProcessSelect, operationProcessOptions, operationProductSelect.value, "未選択");
  const selected = operationProcessSelect.selectedOptions[0];
  updateOperatorCandidates(operationUserSelect, selected?.dataset.processMasterId || "");
}

if (operationProductSelect && operationProcessSelect) {
  operationProductSelect.addEventListener("change", refreshOperationProcesses);
  operationProcessSelect.addEventListener("change", () => {
    const selected = operationProcessSelect.selectedOptions[0];
    updateOperatorCandidates(operationUserSelect, selected?.dataset.processMasterId || "");
  });
  refreshOperationProcesses();
}

const outsourceProcessOptions = snapshotProcessOptions(outsourceProcessSelect);
function refreshOutsourceProcesses() {
  if (!outsourceProductSelect || !outsourceProcessSelect) return;
  rebuildProcessSelect(outsourceProcessSelect, outsourceProcessOptions, outsourceProductSelect.value, "外注工程を選択");
}

if (outsourceProductSelect && outsourceProcessSelect) {
  outsourceProductSelect.addEventListener("change", refreshOutsourceProcesses);
  refreshOutsourceProcesses();
}

function showScheduleMessage(message) {
  if (!dndMessage) return;
  dndMessage.textContent = message;
  dndMessage.classList.remove("hidden");
  window.setTimeout(() => dndMessage.classList.add("hidden"), 5000);
}

function plannedStartFromSlot(slot) {
  if (slot.dataset.plannedStart) {
    return slot.dataset.plannedStart;
  }
  return `${slot.dataset.date}T${slot.dataset.time}`;
}

function slotFromTrackPoint(track, clientX) {
  const startText = track.dataset.timelineStart;
  const endText = track.dataset.timelineEnd;
  if (!startText || !endText) return null;
  const rect = track.getBoundingClientRect();
  const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(rect.width, 1)));
  const startMs = new Date(startText).getTime();
  const endMs = new Date(endText).getTime();
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs) return null;
  const snapMs = 30 * 60 * 1000;
  const snappedMs = Math.round((startMs + (endMs - startMs) * ratio) / snapMs) * snapMs;
  const planned = new Date(Math.max(startMs, Math.min(endMs - snapMs, snappedMs)));
  const pad = (value) => String(value).padStart(2, "0");
  const plannedStart = `${planned.getFullYear()}-${pad(planned.getMonth() + 1)}-${pad(planned.getDate())}T${pad(planned.getHours())}:${pad(planned.getMinutes())}`;
  return {
    dataset: {
      machineId: track.dataset.machineId || draggedMachineId || "",
      plannedStart,
    },
  };
}

async function moveSchedule(scheduleId, slot) {
  if (scheduleReadOnly) return;
  const machineId = Number(slot.dataset.machineId || draggedMachineId);
  const response = await fetch(`/api/schedules/${scheduleId}/move`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      machine_id: machineId,
      planned_start_at: plannedStartFromSlot(slot),
    }),
  });
  const result = await response.json();
  if (!response.ok || !result.ok) {
    showScheduleMessage(result.message || "予定を変更できませんでした。");
    return;
  }
  window.location.reload();
}

document.querySelectorAll(".schedule-bar").forEach((bar) => {
  bar.addEventListener("dragstart", (event) => {
    if (scheduleReadOnly) return;
    draggedScheduleId = bar.dataset.scheduleId;
    draggedMachineId = bar.dataset.machineId;
    bar.classList.add("dragging");
    event.dataTransfer.setData("text/plain", draggedScheduleId);
    event.dataTransfer.effectAllowed = "move";
  });

  bar.addEventListener("dragend", () => {
    bar.classList.remove("dragging");
    draggedMachineId = null;
    document.querySelectorAll(".schedule-slot.drop-target").forEach((slot) => {
      slot.classList.remove("drop-target");
    });
  });

  bar.addEventListener("touchstart", () => {
    if (scheduleReadOnly) return;
    draggedScheduleId = bar.dataset.scheduleId;
    draggedMachineId = bar.dataset.machineId;
    bar.classList.add("dragging");
  }, { passive: true });

  bar.addEventListener("touchend", async (event) => {
    if (scheduleReadOnly) return;
    const touch = event.changedTouches[0];
    const target = document.elementFromPoint(touch.clientX, touch.clientY);
    const slot = target?.closest?.(".schedule-slot") || (target?.closest?.(".gantt-lane-track") ? slotFromTrackPoint(target.closest(".gantt-lane-track"), touch.clientX) : null);
    bar.classList.remove("dragging");
    if (slot && draggedScheduleId) {
      await moveSchedule(draggedScheduleId, slot);
    }
    draggedScheduleId = null;
    draggedMachineId = null;
  });

  bar.addEventListener("click", (event) => {
    if (bar.dataset.productUrl) {
      event.preventDefault();
      event.stopPropagation();
      if (!actionMenu) {
        window.location.href = bar.dataset.productUrl;
        return;
      }
      const detailLink = actionMenu.querySelector("[data-action='product-detail']");
      const editLink = actionMenu.querySelector("[data-action='schedule-edit']");
      if (detailLink) detailLink.href = bar.dataset.productUrl;
      if (editLink) editLink.href = bar.dataset.editUrl || `/schedules/${bar.dataset.scheduleId}/edit`;
      actionMenu.style.left = `${event.clientX}px`;
      actionMenu.style.top = `${event.clientY}px`;
      actionMenu.classList.remove("hidden");
      return;
    }
    if (!bar.dataset.detail) return;
    event.preventDefault();
    const detail = JSON.parse(bar.dataset.detail);
    const panel = document.getElementById("schedule-detail-panel");
    if (!panel) return;
    Object.entries(detail).forEach(([key, value]) => {
      const target = panel.querySelector(`[data-detail-field="${key}"]`);
      if (target) target.textContent = value || "-";
    });
    const edit = panel.querySelector("[data-detail-edit]");
    if (edit) edit.href = `/schedules/${bar.dataset.scheduleId}/edit`;
    panel.classList.remove("hidden");
    panel.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  bar.addEventListener("contextmenu", (event) => {
    if (scheduleReadOnly) return;
    if (!contextMenu) return;
    event.preventDefault();
    contextScheduleId = bar.dataset.scheduleId;
    const edit = contextMenu.querySelector("[data-action='edit']");
    if (edit) edit.href = `/schedules/${contextScheduleId}/edit`;
    contextMenu.style.left = `${event.clientX}px`;
    contextMenu.style.top = `${event.clientY}px`;
    contextMenu.classList.remove("hidden");
  });
});

document.querySelectorAll(".gantt-lane-track").forEach((track) => {
  track.addEventListener("dragover", (event) => {
    if (scheduleReadOnly) return;
    event.preventDefault();
    track.classList.add("drop-target");
    event.dataTransfer.dropEffect = "move";
  });

  track.addEventListener("dragleave", () => {
    track.classList.remove("drop-target");
  });

  track.addEventListener("drop", async (event) => {
    if (scheduleReadOnly) return;
    event.preventDefault();
    track.classList.remove("drop-target");
    const scheduleId = event.dataTransfer.getData("text/plain") || draggedScheduleId;
    const slot = slotFromTrackPoint(track, event.clientX);
    if (scheduleId && slot) {
      await moveSchedule(scheduleId, slot);
    }
  });
});

document.querySelectorAll(".schedule-slot").forEach((slot) => {
  slot.addEventListener("dragover", (event) => {
    if (scheduleReadOnly) return;
    event.preventDefault();
    slot.classList.add("drop-target");
    event.dataTransfer.dropEffect = "move";
  });

  slot.addEventListener("dragleave", () => {
    slot.classList.remove("drop-target");
  });

  slot.addEventListener("drop", async (event) => {
    if (scheduleReadOnly) return;
    event.preventDefault();
    slot.classList.remove("drop-target");
    const scheduleId = event.dataTransfer.getData("text/plain") || draggedScheduleId;
    if (scheduleId) {
      await moveSchedule(scheduleId, slot);
    }
  });
});

if (contextMenu) {
  contextMenu.querySelectorAll("[data-status]").forEach((button) => {
    button.addEventListener("click", async () => {
      if (!contextScheduleId) return;
      const response = await fetch(`/api/schedules/${contextScheduleId}/status`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: button.dataset.status }),
      });
      const result = await response.json();
      if (!response.ok || !result.ok) {
        showScheduleMessage(result.message || "ステータスを変更できませんでした。");
        return;
      }
      window.location.reload();
    });
  });

  document.addEventListener("click", (event) => {
    if (!contextMenu.contains(event.target)) {
      contextMenu.classList.add("hidden");
    }
  });
}

if (actionMenu) {
  actionMenu.addEventListener("click", (event) => {
    event.stopPropagation();
  });
  document.addEventListener("click", (event) => {
    if (!actionMenu.contains(event.target)) {
      actionMenu.classList.add("hidden");
    }
  });
}
