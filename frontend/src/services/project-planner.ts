/**
 * Chat flow for the project planner (backend: POST /projetos and the scheduling routes).
 *
 * A message that describes a project goes to the Planejador. The deadline is read by the
 * backend Supervisor from the message itself ("até amanhã", "tenho uma semana", "20/12",
 * "em 3 meses"...). Without one, the plan is made anyway and the assistant asks only for
 * the deadline; the answer is read by the backend too. Then the assistant offers to place
 * the steps on the calendar (deadline class + preview) and creates them after a "yes".
 * Both questions are answered with the Sim and Não buttons (answerProjectPlanner):
 * typed text never confirms anything.
 * Everything else (free slots, single events) stays with the Supervisor chat stream.
 */
import { formatLongDate, formatShortDate, formatTimeRange } from "@/lib/format";
import {
  classifyConfirmation,
  isCalendarRequest,
  isProjectRequest,
  normalizeText as normalize,
} from "@/lib/intent";
import type { AllDayRequest, ConfirmationLabels, ModelId, ProjectPlan } from "@/lib/types";
import { toCalendarEvent } from "./contracts";
import { ApiError } from "./http";
import type { InferenceChunk } from "./inference-service";
import { NOT_UNDERSTOOD, projectService, scheduleService, type SchedulePreviewDto } from "./project-service";

/** Project planned without a deadline: the next message should bring it. */
let pendingProject: { description: string; draft: ProjectPlan } | null = null;

/** Project the planner did not understand (or the Supervisor asked for one): the next message adds details. */
let awaitingDetails: { description: string; deadline: string | null } | null = null;

/** Plan shown in the thread, waiting for "Sim" to be placed on the calendar. */
let pendingSchedule: { plan: ProjectPlan; goal: string } | null = null;

/** Preview of the calendar slots shown; waiting for the final "Sim" to create them. */
let awaitingConfirm = false;
/** Busy all-day days shown on the day picker; waiting for the user's choice. */
let awaitingAllDay: AllDayRequest | null = null;

export function resetProjectPlanner(): void {
  pendingProject = null;
  awaitingDetails = null;
  pendingSchedule = null;
  if (awaitingConfirm) void scheduleService.confirm(false).catch(() => undefined);
  awaitingConfirm = false;
  // The backend question is cleared by POST /chat/reiniciar (or by the next plan).
  awaitingAllDay = null;
}

/** Called when the backend answers "não entendi" and asks for a project (NDJSON "pedir_projeto"). */
export function expectProjectDescription(): void {
  awaitingDetails = { description: "", deadline: null };
}

const PROJECT =
  /\b(projeto|app|aplicativo|sistema|site|plataforma|api|software|produto|startup|mvp|jogo|game|dashboard|chatbot|bot|plano|planej\w*|planeje|tcc|monografia)\b|\b(quero|preciso|vou|gostaria de|pretendo)\s+(criar|desenvolver|construir|fazer|montar|lancar|entregar|programar|implementar)\b/;
/** Single appointments belong to the Supervisor ("crie uma reunião amanhã das 13h às 14h"). */
const SINGLE_ITEM = /\b(evento|compromisso|reuniao|lembrete|consulta)\b/;
/** Calendar questions keep going to the Supervisor ("quais meus horários livres?"). */
const CALENDAR = /\b(agenda|horarios?|livres?|ocupad\w*)\b/;

/**
 * The user changed the dependencies of a step on the plan card (before "Sim").
 * Returns the updated plan, or null when this plan is no longer waiting to be scheduled.
 */
export function updatePendingDependencies(step: number, dependsOn: number[]): ProjectPlan | null {
  if (!pendingSchedule || awaitingConfirm) return null;
  const plan: ProjectPlan = {
    ...pendingSchedule.plan,
    tasks: pendingSchedule.plan.tasks.map((task) =>
      task.step === step ? { ...task, dependsOn: [...dependsOn].sort((a, b) => a - b) } : task,
    ),
  };
  pendingSchedule = { ...pendingSchedule, plan };
  return plan;
}

/** True while a plan, the busy-day picker or a calendar preview waits for an answer. */
export function awaitingProjectAnswer(): boolean {
  return awaitingConfirm || pendingSchedule !== null || awaitingAllDay !== null;
}

const WEEKDAYS = ["dom", "seg", "ter", "qua", "qui", "sex", "sáb"];

/** "2026-12-08" -> "seg 08/12" (the date is a calendar day, read at noon to dodge time zones). */
export function busyDayLabel(isoDate: string): string {
  const day = new Date(`${isoDate}T12:00:00`);
  return `${WEEKDAYS[day.getDay()]} ${String(day.getDate()).padStart(2, "0")}/${String(day.getMonth() + 1).padStart(2, "0")}`;
}

/** What the user "said" by answering the day picker, shown as their message. */
export function describeAllDayChoice(days: string[]): string {
  if (days.length === 0) return "Não liberar nenhum dia";
  const labels = [...days].sort().map(busyDayLabel);
  const list = labels.length === 1 ? labels[0] : `${labels.slice(0, -1).join(", ")} e ${labels.at(-1)}`;
  return `Liberar ${list}`;
}

/** The day picker answer: the released dates ([] keeps every busy day free of steps). */
export async function* answerAllDayAuthorization(
  days: string[],
  signal?: AbortSignal,
): AsyncGenerator<InferenceChunk> {
  const request = awaitingAllDay;
  if (!request) return;
  yield {
    type: "status",
    value: days.length > 0 ? "Recalculando o prazo com os dias liberados…" : "Montando a prévia sem usar esses dias…",
  };
  const preview = await scheduleService.authorizeAllDay(days, signal);
  if (preview.status === "erro" && !preview.classificacao && !preview.dados?.classificacao) {
    // The choice was refused (e.g. a day that is not busy): the question is still open.
    yield { type: "token", value: preview.mensagem };
    yield { type: "all_day_request", request };
    return;
  }
  awaitingAllDay = null;
  yield* showSchedulePreview(preview);
}

/** A click on Sim or Não for the pending plan or calendar preview. */
export async function* answerProjectPlanner(
  confirmed: boolean,
  signal?: AbortSignal,
): AsyncGenerator<InferenceChunk> {
  if (awaitingConfirm) {
    yield* confirmSchedule(confirmed, signal);
    return;
  }
  if (!pendingSchedule) return;
  if (!confirmed) {
    pendingSchedule = null;
    yield { type: "token", value: "Tudo bem, não mexi na sua agenda. O plano continua aqui no cartão." };
    yield { type: "conversation_end" };
    return;
  }
  yield* previewSchedule(pendingSchedule.plan, pendingSchedule.goal, signal);
}

/** Decides who answers this message: the planner flow (true) or the Supervisor stream. */
export function routeToProjectPlanner(text: string): boolean {
  const t = normalize(text);

  // A plan or a calendar preview is waiting for the buttons: any typed message is
  // ours, and projectPlannerStream just shows the buttons again.
  if (awaitingProjectAnswer()) return true;

  // A project that mentions "agenda" or "consulta" is still a project.
  if (isProjectRequest(text)) return true;

  // Details of a project may talk about calendars; only a clear calendar request leaves.
  const calendar = awaitingDetails ? isCalendarRequest(text) : SINGLE_ITEM.test(t) || CALENDAR.test(t);
  if (calendar) {
    pendingProject = null;
    awaitingDetails = null;
    return false;
  }
  if (pendingProject || awaitingDetails) return classifyConfirmation(text) !== false;
  return PROJECT.test(t);
}

/** Deadline at noon so the long date never slips a day across time zones. */
const longDate = (isoDate: string) => formatLongDate(`${isoDate}T12:00:00`);

function summarize(plan: ProjectPlan): string {
  const total = plan.tasks.reduce((sum, task) => sum + task.storyPoints, 0);
  const minutes = plan.tasks.reduce((sum, task) => sum + (task.estimatedMinutes ?? task.storyPoints * 60), 0);
  const perPoint = total > 0 ? Math.round(minutes / total) : 60;
  const hours = Math.round((minutes / 60) * 10) / 10;
  const days = Math.round(
    (Date.parse(`${plan.deadline}T12:00:00`) - Date.now()) / (24 * 60 * 60 * 1000),
  );
  const first = plan.tasks[0];
  return [
    `Montei um plano em **${plan.tasks.length} etapas** para entregar até **${longDate(plan.deadline)}**${days > 0 ? ` (${days} dias)` : ""}. Esforço total estimado pela rede neural: **${total} story points** (≈ **${hours.toLocaleString("pt-BR")} h** de trabalho, 1 story point = ${perPoint} min).`,
    "",
    `Comece pela etapa 1, **${first.title}**: o mais difícil é dar o primeiro passo. Abra cada etapa no cartão abaixo para ver o objetivo, os entregáveis e a demonstração.`,
  ].join("\n");
}

/** "Quero desenvolver um app de controle de gastos" -> "App de controle de gastos". */
function goalFromDescription(description: string): string {
  const named = description.match(/\b(tcc|monografia|disserta[çc][ãa]o|tese)\b/i);
  if (named) return named[1].length <= 3 ? named[1].toUpperCase() : named[1];
  const words = description
    .trim()
    .replace(/^.*?\b(?:criar|desenvolver|construir|fazer|montar|lançar|lancar|entregar|programar|implementar)\s+/i, "")
    .replace(/^(?:um|uma|o|a|meu|minha)\s+/i, "")
    .replace(/[,.;:!?].*$/s, "")
    .split(/\s+/)
    .slice(0, 6)
    .join(" ");
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "Projeto";
}

const ASK_DEADLINE =
  "Qual é o **prazo de entrega**? Pode ser uma data (*20/12*, *20 de dezembro*) ou um tempo (*até amanhã*, *tenho uma semana*, *em 3 meses*).";

/** Turns a 422 from the backend (date that does not exist or already passed) into a reply. */
function isDeadlineError(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status === 422;
}

export async function* projectPlannerStream(
  text: string,
  modelId: ModelId,
  signal?: AbortSignal,
): AsyncGenerator<InferenceChunk> {
  if (awaitingAllDay) {
    yield { type: "token", value: "Escolha no cartão quais dias posso usar para as etapas." };
    yield { type: "all_day_request", request: awaitingAllDay };
    return;
  }
  if (awaitingProjectAnswer()) {
    yield { type: "token", value: "Use os botões **Sim** ou **Não** para responder." };
    yield { type: "confirmation_request" };
    return;
  }

  // The answer to "qual é o prazo?": the plan is already made, only the date is missing.
  if (pendingProject && !PROJECT.test(normalize(text))) {
    const pending = pendingProject;
    let deadline: string | null;
    try {
      deadline = await projectService.interpretDeadline(text, signal);
    } catch (error) {
      if (!isDeadlineError(error)) throw error;
      yield { type: "token", value: error.message };
      return;
    }
    if (!deadline) {
      yield { type: "token", value: `Não consegui entender o prazo. ${ASK_DEADLINE}` };
      return;
    }
    pendingProject = null;
    yield* offerPlan({ ...pending.draft, deadline }, pending.description);
    return;
  }

  const details = awaitingDetails;
  awaitingDetails = null;
  pendingProject = null;
  const description = details?.description ? `${details.description}\n${text}` : text;

  yield {
    type: "status",
    value: "Dividindo o projeto em etapas e estimando os story points. Isso pode levar alguns minutos…",
  };
  let planned;
  try {
    planned = await projectService.planProject(description, details?.deadline ?? null, modelId, signal);
  } catch (error) {
    if (error instanceof ApiError && error.kind === NOT_UNDERSTOOD) {
      awaitingDetails = { description, deadline: details?.deadline ?? null };
      yield { type: "token", value: error.message };
      return;
    }
    if (isDeadlineError(error)) {
      // Date that does not exist or already passed: ask again, keep the project.
      awaitingDetails = { description, deadline: null };
      yield { type: "token", value: error.message };
      return;
    }
    throw error;
  }

  if (planned.needsDeadline) {
    pendingProject = { description, draft: planned.plan };
    yield {
      type: "token",
      value: `Bora destravar esse projeto! Já dividi em **${planned.plan.tasks.length} etapas**. ${ASK_DEADLINE}`,
    };
    return;
  }
  yield* offerPlan(planned.plan, description);
}

/** Shows the plan card and offers to place the steps on the calendar. */
function* offerPlan(plan: ProjectPlan, description: string): Generator<InferenceChunk> {
  pendingSchedule = { plan, goal: goalFromDescription(description) };
  yield {
    type: "token",
    value:
      `${summarize(plan)}\n\n` +
      "**Antes de responder, confira as dependências no cartão:** clique nos números em *Depende de* para " +
      "dizer o que precisa ficar pronto antes de cada etapa. As que não dependem de nenhuma podem ser feitas em qualquer ordem.\n\n" +
      `Quer que eu encaixe essas etapas nos seus horários livres do Google Agenda até **${longDate(plan.deadline)}**?`,
  };
  yield { type: "project_plan", plan };
  yield { type: "confirmation_request" };
}

const CLASS_LABEL = { tranquilo: "🟢 Prazo tranquilo", corrido: "🟡 Prazo corrido", impossivel: "🔴 Prazo impossível" };

/** Asks the Supervisor to classify the deadline and lay the steps on free slots (nothing created yet). */
async function* previewSchedule(
  plan: ProjectPlan,
  goal: string,
  signal?: AbortSignal,
): AsyncGenerator<InferenceChunk> {
  yield { type: "status", value: "Classificando o prazo e procurando horários livres na sua agenda…" };
  const preview = await scheduleService.preview(plan, signal);
  // Cleared only after the backend answered: a failed request can be retried.
  pendingSchedule = null;
  yield* showSchedulePreview(preview);
}

function* showSchedulePreview(preview: SchedulePreviewDto): Generator<InferenceChunk> {
  if (preview.status === "autorizacao_dia_inteiro") {
    const dados = preview.dados ?? {};
    const days = (dados.dias ?? []).map((day) => ({ date: day.data, events: day.eventos }));
    if (days.length === 0 || !dados.classificacao_original || !dados.classificacao_alternativa) {
      yield { type: "token", value: preview.mensagem };
      yield { type: "conversation_end" };
      return;
    }
    awaitingAllDay = {
      days,
      respecting: dados.classificacao_original,
      releasingAll: dados.classificacao_alternativa,
    };
    // The card shows the days and both deadline classes; the text only frames it.
    yield {
      type: "token",
      value:
        days.length === 1
          ? "Antes do prazo há um dia marcado como **ocupado o dia inteiro** na sua agenda. Por padrão, não coloco etapas nele. Veja no cartão como fica o prazo e me diga se posso usar esse dia."
          : `Antes do prazo há **${days.length} dias** marcados como **ocupado o dia inteiro** na sua agenda. Por padrão, não coloco etapas neles. Veja no cartão como fica o prazo e escolha quais dias posso usar.`,
    };
    yield { type: "all_day_request", request: awaitingAllDay };
    return;
  }
  const slots = preview.dados?.eventos ?? [];
  const kind = preview.classificacao ?? preview.dados?.classificacao;
  const heading = kind ? `**${CLASS_LABEL[kind]}.** ` : "";

  if (preview.status !== "confirmacao" || slots.length === 0) {
    // Impossible deadline (or nothing to place): this plan ends here.
    yield { type: "token", value: `${heading}${preview.mensagem}` };
    yield { type: "conversation_end" };
    return;
  }

  awaitingConfirm = true;
  const released = new Set(preview.dados?.dias_liberados ?? []);
  const lines = slots.map(
    (slot) =>
      `- **${slot.titulo.replace(/^\[Destrava\]\s*/, "")}** · ${formatShortDate(slot.inicio)}, ${formatTimeRange(slot.inicio, slot.fim)}` +
      (released.has(slot.inicio.slice(0, 10)) ? " · ⚠️ *dia liberado*" : ""),
  );
  const what = slots.length === 1 ? "este evento" : `estes ${slots.length} eventos`;
  const changed = preview.prazo_alterado === true;
  // The deadline changed because of the released days: ask the user to be sure.
  const message = changed
    ? `${preview.mensagem.replace(/\s*Confira a previa e responda 'sim' ou 'nao'\.?/i, "")}`
    : `${heading}${preview.mensagem.replace(/\s*Confira a previa e responda 'sim' ou 'nao'\.?/i, "")}`;
  yield {
    type: "token",
    value: [
      message,
      "",
      ...lines,
      "",
      changed
        ? `**Tem certeza?** Criar ${what} na sua agenda, usando os dias liberados?`
        : `Criar ${what} na sua agenda?`,
    ].join("\n"),
  };
  const labels: ConfirmationLabels | undefined = changed
    ? { yes: "Tenho certeza, criar", no: "Cancelar" }
    : undefined;
  yield labels ? { type: "confirmation_request", labels } : { type: "confirmation_request" };
}

/** Creates (or drops) the previewed slots; each created event becomes a calendar card. */
async function* confirmSchedule(confirmed: boolean, signal?: AbortSignal): AsyncGenerator<InferenceChunk> {
  if (confirmed) yield { type: "status", value: "Criando os eventos no Google Agenda…" };
  const result = await scheduleService.confirm(confirmed, signal);
  awaitingConfirm = false;
  yield { type: "token", value: result.mensagem };
  for (const dto of result.dados?.eventos_criados ?? []) {
    const snapshot = toCalendarEvent(dto);
    yield { type: "calendar_action", action: { type: "created", eventId: snapshot.id, snapshot } };
  }
  // Scheduled, cancelled or failed: either way this plan is settled.
  yield { type: "conversation_end" };
}
