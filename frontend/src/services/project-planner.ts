/**
 * Chat flow for the project planner (backend: POST /projetos and the scheduling routes).
 *
 * A message that describes a project first gets a deadline form (a date field with a calendar):
 * pre-filled with the deadline read from the message ("até amanhã", "tenho uma semana",
 * "20/12"...), or empty when there is none. The Planejador only runs after the user confirms
 * a date that has not passed, and always receives that date. Then the assistant offers to
 * place the steps on the calendar (deadline class + preview) and creates them after a "yes".
 * The plan is answered with "Confirmar plano" / "Cancelar plano" and the calendar preview with
 * "Agendar" / "Cancelar" (answerProjectPlanner):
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
import { createId } from "@/lib/format";
import type { AllDayRequest, DeadlineRequest, ModelId, ProjectPlan, ProjectTask } from "@/lib/types";
import { toCalendarEvent } from "./contracts";
import { ApiError } from "./http";
import type { InferenceChunk } from "./inference-service";
import { NOT_UNDERSTOOD, projectService, scheduleService, type SchedulePreviewDto } from "./project-service";

/** Project waiting for its deadline in the form; only the form with this id can send it. */
let awaitingDeadline: { id: string; description: string } | null = null;

/** Project the planner did not understand (or the Supervisor asked for one): the next message adds details. */
let awaitingDetails: { description: string; deadline: string | null } | null = null;

/** Plan shown in the thread, waiting for "Confirmar plano" to be placed on the calendar. */
let pendingSchedule: { plan: ProjectPlan; goal: string } | null = null;

/** Preview of the calendar slots shown; waiting for "Agendar" to create them. */
let awaitingConfirm = false;
/** Busy all-day days shown on the day picker; waiting for the user's choice. */
let awaitingAllDay: AllDayRequest | null = null;

export function resetProjectPlanner(): void {
  awaitingDeadline = null;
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
 * The user changed the dependencies of a step on the plan card (before "Confirmar plano").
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

/**
 * A step of the plan card was replanned (or put back with "Desfazer"), before "Confirmar plano".
 * Returns the updated plan, or null when this plan is no longer waiting to be scheduled.
 */
export function replacePendingTask(task: ProjectTask): ProjectPlan | null {
  if (!pendingSchedule || awaitingConfirm) return null;
  const plan: ProjectPlan = {
    ...pendingSchedule.plan,
    tasks: pendingSchedule.plan.tasks.map((current) =>
      // "Sugestão da IA" keeps going back to the planner's first guess.
      current.step === task.step
        ? { ...task, suggestedDependsOn: current.suggestedDependsOn ?? task.suggestedDependsOn }
        : current,
    ),
  };
  pendingSchedule = { ...pendingSchedule, plan };
  return plan;
}

/** The plan waiting for "Confirmar plano", as the planner keeps it (null when none). */
export function pendingPlan(): ProjectPlan | null {
  return awaitingConfirm ? null : (pendingSchedule?.plan ?? null);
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

/** A click on the buttons of the pending plan or calendar preview. */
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
    awaitingDetails = null;
    // Typing something else drops the deadline form that was waiting.
    awaitingDeadline = null;
    return false;
  }
  if (awaitingDetails) return classifyConfirmation(text) !== false;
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

/** Turns a 422 from the backend (date that does not exist or already passed) into a reply. */
function isDeadlineError(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status === 422;
}

/** Today in the user's time zone, as YYYY-MM-DD (the earliest deadline the form accepts). */
export function todayIso(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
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
    const labels = awaitingConfirm ? SCHEDULE_LABELS : PLAN_LABELS;
    yield { type: "token", value: `Use os botões **${labels.yes}** ou **${labels.no}** para responder.` };
    yield { type: "confirmation_request", labels };
    return;
  }

  const details = awaitingDetails;
  awaitingDetails = null;
  awaitingDeadline = null;
  const description = details?.description ? `${details.description}\n${text}` : text;

  // More details for a project whose deadline was already confirmed: plan again with that date.
  if (details?.deadline) {
    yield* planProject(description, details.deadline, modelId, signal);
    return;
  }
  yield* askDeadline(description, signal);
}

/** The deadline form: pre-filled with the deadline written in the description, if any. */
async function* askDeadline(description: string, signal?: AbortSignal): AsyncGenerator<InferenceChunk> {
  let detected: string | null = null;
  let notice: string | null = null;
  try {
    detected = await projectService.interpretDeadline(description, signal);
  } catch (error) {
    // A date that does not exist or already passed: the field starts empty, with the reason.
    if (!isDeadlineError(error)) throw error;
    notice = error.message.replace(/\s*Qual é a nova data de entrega\?$/, " Escolha uma nova data.");
  }
  const request: DeadlineRequest = { id: createId("prazo"), detected, notice };
  awaitingDeadline = { id: request.id, description };
  yield {
    type: "token",
    value: "Bora destravar esse projeto! Antes de dividir em etapas, confirme o **prazo de entrega** no calendário abaixo.",
  };
  yield { type: "deadline_request", request };
}

/**
 * The deadline form was sent: plans the project with that date (the Planejador always gets it).
 * `requestId` must be the form still waiting; an older form (the user moved on) does nothing.
 */
export async function* planWithDeadline(
  requestId: string,
  deadline: string,
  modelId: ModelId,
  signal?: AbortSignal,
): AsyncGenerator<InferenceChunk> {
  const pending = awaitingDeadline;
  if (!pending || pending.id !== requestId) {
    yield { type: "token", value: `Esse prazo era de um pedido anterior, que já foi encerrado.\n\n${NEW_PROJECT_REQUEST}` };
    return;
  }
  if (!/^\d{4}-\d{2}-\d{2}$/.test(deadline) || deadline < todayIso()) {
    yield { type: "token", value: "Escolha uma data de entrega a partir de hoje." };
    return;
  }
  awaitingDeadline = null;
  yield* planProject(pending.description, deadline, modelId, signal);
}

/** "Cancelar" on the deadline form: the project waiting for its date is dropped. */
export async function* cancelDeadlineRequest(requestId: string): AsyncGenerator<InferenceChunk> {
  if (awaitingDeadline?.id === requestId) awaitingDeadline = null;
  yield {
    type: "token",
    value:
      "Tudo bem, cancelei o planejamento desse projeto. Quando quiser, descreva outro projeto " +
      "ou peça algo da sua agenda.",
  };
}

async function* planProject(
  description: string,
  deadline: string,
  modelId: ModelId,
  signal?: AbortSignal,
): AsyncGenerator<InferenceChunk> {
  yield {
    type: "status",
    value: "Dividindo o projeto em etapas e estimando os story points. Isso pode levar alguns minutos…",
  };
  let planned;
  try {
    planned = await projectService.planProject(description, deadline, modelId, signal);
  } catch (error) {
    if (error instanceof ApiError && error.kind === NOT_UNDERSTOOD) {
      // The next message is a new, complete request (its own deadline too): it goes to the
      // planner again, but nothing of this one is kept.
      awaitingDetails = { description: "", deadline: null };
      yield { type: "token", value: error.message };
      return;
    }
    if (isDeadlineError(error)) {
      // The backend refused the date (it passed while the form was open): ask for it again.
      yield { type: "token", value: error.message };
      yield* askDeadline(description, signal);
      return;
    }
    throw error;
  }
  yield* offerPlan({ ...planned.plan, deadline }, description);
}

/** Shows the plan card and offers to place the steps on the calendar. */
function* offerPlan(plan: ProjectPlan, description: string): Generator<InferenceChunk> {
  pendingSchedule = { plan, goal: goalFromDescription(description) };
  yield {
    type: "token",
    value:
      `${summarize(plan)}\n\n` +
      "**Antes de responder, confira as dependências no cartão:** clique nos números em *Depende de* para " +
      "dizer o que precisa ficar pronto antes de cada etapa. As que não dependem de nenhuma podem ser feitas em qualquer ordem. " +
      "Se alguma etapa não ficou boa, use **Replanejar** e diga o que mudar.\n\n" +
      `Quer que eu encaixe essas etapas nos seus horários livres do Google Agenda até **${longDate(plan.deadline)}**?`,
  };
  yield { type: "project_plan", plan };
  yield { type: "confirmation_request", labels: PLAN_LABELS };
}

/**
 * After a planning failure: nothing of the previous request is kept, the user sends it all again.
 * Exported so the chat can use the same words for other failures.
 */
export const NEW_PROJECT_REQUEST =
  "**Para tentar de novo, envie um novo pedido completo, em uma única mensagem**, descrevendo o projeto " +
  "inteiro: o que o software faz, onde ele roda, as funcionalidades, as tecnologias (se tiver) e o prazo. " +
  'Por exemplo: _"Quero criar um app de receitas para celular em React Native, com backend em Node.js e ' +
  'banco PostgreSQL: cadastro e login, busca por ingrediente e favoritos. Prazo de 3 semanas."_';

/** Buttons of the two questions: the plan, then the calendar preview. */
const PLAN_LABELS = { yes: "Confirmar plano", no: "Cancelar plano" };
const SCHEDULE_LABELS = { yes: "Agendar", no: "Cancelar" };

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
    yield { type: "token", value: `${heading}${preview.mensagem}\n\n${NEW_PROJECT_REQUEST}` };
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
  // The deadline changed because of the released days: the buttons ask the user to be sure.
  yield {
    type: "confirmation_request",
    labels: changed ? { yes: "Tenho certeza, criar", no: "Cancelar" } : SCHEDULE_LABELS,
  };
}

/** Creates (or drops) the previewed slots; each created event becomes a calendar card. */
async function* confirmSchedule(confirmed: boolean, signal?: AbortSignal): AsyncGenerator<InferenceChunk> {
  if (confirmed) yield { type: "status", value: "Criando os eventos no Google Agenda…" };
  const result = await scheduleService.confirm(confirmed, signal);
  awaitingConfirm = false;
  // Failed to create: the plan is settled anyway, so the user starts a new request.
  yield { type: "token", value: result.status === "erro" ? `${result.mensagem}\n\n${NEW_PROJECT_REQUEST}` : result.mensagem };
  for (const dto of result.dados?.eventos_criados ?? []) {
    const snapshot = toCalendarEvent(dto);
    yield { type: "calendar_action", action: { type: "created", eventId: snapshot.id, snapshot } };
  }
  // Scheduled, cancelled or failed: either way this plan is settled.
  yield { type: "conversation_end" };
}
