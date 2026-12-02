/**
 * First-run questions in the chat, before any request goes to the agents:
 *
 *   1. Sleep: when the user goes to sleep and wakes up. Saved on the account (PUT /perfil/sono);
 *      the backend never schedules anything in that window.
 *   2. Free time ("hora livre"): the shortest gap in the calendar that is worth a task
 *      (15, 30, 45, 60 min or any value from 10 to 240). Saved on the account
 *      (PUT /perfil/hora-livre); smaller gaps are never offered to the planner.
 *      Accounts that never answered it keep the backend default of 30 min.
 *   3. Story-point calibration: how long the user would take for each sample task of
 *      GET /calibracao (known story points). The backend turns the answers into the user's
 *      minutes per story point, used for every estimate from then on.
 *
 * Answers are free text ("11 da noite", "1h30", "pular") read by the backend
 * (POST /perfil/interpretar). "configurar sono", "configurar hora livre" and "calibrar"
 * restart a step later on. Those reconfigurations show a "Parar" button that leaves the question
 * without changing anything. The first-run questions have none.
 *
 * Calibration needs MIN_CALIBRATION_ANSWERS answers: every question shows how many are missing,
 * and the "Pular" button only appears while skipping still leaves room for the minimum.
 */
import { ApiError } from "./http";
import type { InferenceChunk } from "./inference-service";
import {
  type CalibrationQuestionDto,
  MIN_CALIBRATION_ANSWERS,
  MIN_FREE_SLOT_RANGE,
  type ProfileDto,
  profileService,
} from "./profile-service";

/**
 * `canStop`: a reconfiguration the user may leave without changing anything ("Parar" button).
 * The first-run questions have none; a calibration started with "calibrar" (`firstRun: false`) has it.
 */
type Step =
  /** `choices`: buttons while asking "manhã ou noite?" for an ambiguous bedtime ("10"). */
  | { kind: "sleep"; canStop: boolean; choices?: string[] }
  | { kind: "wake"; sleep: string; canStop: boolean }
  /** `thenCalibrate`: part of the first-run flow, calibration comes next. */
  | { kind: "free_slot"; thenCalibrate: boolean; canStop: boolean }
  | {
      kind: "calibration";
      questions: CalibrationQuestionDto[];
      answers: (number | null)[];
      /** First-run calibration: no "Parar" (the minimum must be answered), only "Pular". */
      firstRun: boolean;
      /** The last answer was a number without unit ("10"): buttons "10 min", "10 horas", "10 dias". */
      unitFor?: number;
    };

type Calibration = Extract<Step, { kind: "calibration" }>;

let account: { email: string; name: string } | null = null;
let email: string | null = null;
let step: Step | null = null;
/** Calibration still missing after the sleep step. */
let needsCalibration = false;
/** The account never chose its "hora livre" (the backend uses 30 min meanwhile). */
let needsFreeSlot = false;

const normalize = (text: string) =>
  text
    .toLowerCase()
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .trim();

const SKIP = /^(pular|pula|pulo|proxima|nao sei|sei la|nao faco ideia|passo|skip)\b/;
const STOP = /^(parar|para|chega|depois|mais tarde|cancelar|cancela|sair)\b/;
const SLEEP_COMMAND = /\b(configurar|mudar|alterar|trocar|ajustar|redefinir)\b.*\b(sono|dormir|acordar)\b|\bhorarios? de sono\b/;
const FREE_SLOT_COMMAND =
  /\b(configurar|mudar|alterar|trocar|ajustar|redefinir)\b.*\bhoras? livres?\b|^(hora livre|tempo minimo livre)$/;
const CALIBRATE_COMMAND = /^(calibrar|recalibrar|refazer (a )?calibracao|calibrar story points?)\b/;

const ASK_SLEEP =
  "**Que horas você costuma dormir?** (ex.: 23h, meia-noite, 1 da manhã)";
const ASK_WAKE = "**E que horas você costuma acordar?** (ex.: 7h, 6:30, 8 da manhã)";
/** "pular" keeps the value in force: the 30 min default, or the one already chosen. */
const askFreeSlotText = () =>
  "**Qual o tempo mínimo que você considera como \"hora livre\" na sua agenda?** " +
  "Brechas menores que isso não serão usadas para encaixar tarefas. " +
  `Escolha uma opção ou digite outro valor (de ${MIN_FREE_SLOT_RANGE.min} a ${MIN_FREE_SLOT_RANGE.max} min, ex.: 20 min, 1h30). ` +
  (needsFreeSlot
    ? "Se preferir, responda **pular** para usar 30 min."
    : "Para manter o valor atual, responda **pular**.");
/** Quick answers for askFreeSlotText(); each one is read by POST /perfil/interpretar like typed text. */
const FREE_SLOT_OPTIONS = ["15 min", "30 min", "45 min", "1 hora"];
/** End of the first-run questions: everything the chat does, not only planning. */
const WHAT_I_DO = [
  "Tudo pronto! Pelo chat eu consigo:",
  "- **Planejar** um projeto até o prazo. Conte onde ele roda, as funcionalidades e as tecnologias: " +
    '"Quero criar um app de receitas para celular em React Native, com backend em Node.js e banco PostgreSQL: cadastro e login, busca de receitas por ingrediente, favoritos e lista de compras. Prazo de 3 semanas."',
  "- **Visualizar** sua agenda e seus horários livres: \"Quais horários livres eu tenho amanhã?\"",
  "- **Agendar** compromissos (com dia e horário de início e fim): \"Marque estudar cálculo amanhã das 14h às 16h\"",
  "- **Editar** ou **excluir** eventos: \"Mude a reunião de sexta para das 16h às 17h\"",
  "",
  "Para ver tudo o que eu faço, abra o menu da sua conta (sua foto, no canto superior direito) e clique em **Funcionalidades**.",
].join("\n");

/** After a reconfiguration ("calibrar"): back to whatever the user was doing. */
const BACK_TO_WORK = "Já pode voltar a planejar projetos ou ver, agendar, editar e excluir eventos pelo chat.";

/** Button that skips a calibration question; read like the typed word (SKIP). */
const SKIP_LABEL = "Pular";

function sleepHours(sleep: string, wake: string): string {
  const toMinutes = (hhmm: string) => {
    const [h, m] = hhmm.split(":").map(Number);
    return h * 60 + m;
  };
  const minutes = (toMinutes(wake) - toMinutes(sleep) + 24 * 60) % (24 * 60);
  return (Math.round((minutes / 60) * 10) / 10).toLocaleString("pt-BR");
}

/** Answers (not skipped) still missing to reach the minimum. */
function missingAnswers(current: Calibration): number {
  const answered = current.answers.filter((minutes) => minutes !== null).length;
  return Math.max(0, MIN_CALIBRATION_ANSWERS - answered);
}

/** The open question may be skipped only if the ones left (after it) can still reach the minimum. */
function canSkip(current: Calibration): boolean {
  const leftAfterThis = current.questions.length - current.answers.length - 1;
  return leftAfterThis >= missingAnswers(current);
}

/** Progress toward the minimum, shown under every question. */
function progress(current: Calibration): string {
  const missing = missingAnswers(current);
  if (missing === 0) {
    return `✅ Mínimo de ${MIN_CALIBRATION_ANSWERS} respostas atingido: as próximas são opcionais, mas deixam a estimativa mais precisa.`;
  }
  const status = `Respondidas: **${MIN_CALIBRATION_ANSWERS - missing} de ${MIN_CALIBRATION_ANSWERS}** obrigatórias.`;
  return canSkip(current) ? status : `${status} Esta pergunta não pode ser pulada para chegar ao mínimo.`;
}

function question(current: Calibration): string {
  const index = current.answers.length;
  const q = current.questions[index];
  return [
    `**Pergunta ${index + 1}/${current.questions.length}: ${q.titulo}**`,
    q.objetivo,
    `- Entregáveis: ${q.entregaveis}`,
    `- Como demonstrar: ${q.demonstracao}`,
    "",
    `Quanto tempo você levaria para fazer isso? (ex.: 2h, 90 min, 1 dia${canSkip(current) ? ", ou **pular**" : ""})`,
    "",
    progress(current),
  ].join("\n");
}

/** `firstRun`: part of the first-run questions (only "Pular"); false for "calibrar" ("Pular" and "Parar"). */
async function startCalibration(firstRun: boolean, signal?: AbortSignal): Promise<string> {
  const questions = await profileService.calibrationQuestions(signal);
  const current: Calibration = { kind: "calibration", questions, answers: [], firstRun };
  step = current;
  const leave = firstRun ? "" : " Para sair sem mudar nada, use o botão **Parar**.";
  return [
    `Agora, ${questions.length} perguntas rápidas para eu calibrar quanto tempo **você** leva por story point. ` +
      "Para cada tarefa, diga quanto tempo levaria trabalhando nela sozinho. " +
      `Responda **pelo menos ${MIN_CALIBRATION_ANSWERS}**; nas que não souber, use o botão **Pular**.${leave}`,
    "",
    question(current),
  ].join("\n");
}

/** Called when the chat opens: the greeting with the first question, or null when the profile is complete. */
export async function startOnboarding(
  user: { email: string; name: string },
  signal?: AbortSignal,
): Promise<string | null> {
  email = user.email;
  account = user;
  const profile: ProfileDto = await profileService.get(user.email, signal);
  needsCalibration = !profile.calibracao;
  needsFreeSlot = !profile.min_free_slot_configurado;
  const firstName = user.name.split(" ")[0];

  if (!profile.sono) {
    step = { kind: "sleep", canStop: false };
    return [
      `Oi, ${firstName}! Antes de começarmos, preciso conhecer sua rotina para nunca marcar nada enquanto você dorme.`,
      "",
      ASK_SLEEP,
    ].join("\n");
  }
  if (needsCalibration) {
    // The free-time question rides along with the pending first-run questions; accounts that
    // already finished onboarding are not interrupted (they keep 30 min, or "configurar hora livre").
    if (needsFreeSlot) {
      step = { kind: "free_slot", thenCalibrate: true, canStop: false };
      return `Oi, ${firstName}! Antes de começarmos, uma pergunta sobre a sua agenda.\n\n${askFreeSlotText()}`;
    }
    return `Oi, ${firstName}! ${await startCalibration(true, signal)}`;
  }
  step = null;
  return null;
}

/** True when the open question can be left with the "Parar" button. */
function stoppable(current: Step | null): boolean {
  if (!current) return false;
  return current.kind === "calibration" ? !current.firstRun : current.canStop;
}

/** Whether the greeting's question shows the "Parar" button. */
export function onboardingCanStop(): boolean {
  return stoppable(step);
}

/** Buttons for the question that is open right now (shown under the greeting), if any. */
export function onboardingQuickReplies(): string[] | undefined {
  if (step?.kind === "free_slot") return [...FREE_SLOT_OPTIONS];
  if (step?.kind === "sleep" && step.choices) return [...step.choices];
  if (step?.kind === "calibration") {
    const units = step.unitFor === undefined ? [] : unitOptions(step.unitFor);
    const options = canSkip(step) ? [...units, SKIP_LABEL] : units;
    return options.length ? options : undefined;
  }
  return undefined;
}

/** "10" -> ["10 min", "10 horas", "10 dias"]: each one is read without doubt by /perfil/interpretar. */
function unitOptions(value: number): string[] {
  const n = String(value).replace(".", ",");
  return [`${n} min`, `${n} horas`, `${n} dias`];
}

/**
 * A bedtime written so it can only mean one hour (it goes back to /perfil/interpretar):
 * "10:00" -> "10h da manhã", "22:00" -> "22h", "00:00" -> "meia-noite", "12:30" -> "meio-dia e meia".
 */
function unambiguousTime(hhmm: string): string {
  const [hour, minute] = hhmm.split(":").map(Number);
  if (hour === 0 && minute === 0) return "meia-noite";
  if (hour === 0 && minute === 30) return "meia-noite e meia";
  if (hour === 12 && minute === 0) return "meio-dia";
  if (hour === 12 && minute === 30) return "meio-dia e meia";
  const base = minute ? `${hour}h${String(minute).padStart(2, "0")}` : `${hour}h`;
  if (hour === 12) return `${base} da tarde`;
  return hour > 0 && hour < 12 ? `${base} da manhã` : base;
}

/** The account whose questions are half-answered (the greeting must be shown again), or null. */
export function pendingOnboarding(): { email: string; name: string } | null {
  return step ? account : null;
}

export function resetOnboarding(): void {
  step = null;
  email = null;
  account = null;
  needsCalibration = false;
  needsFreeSlot = false;
}

/** After "Restaurar padrões": any half-answered question is dropped, nothing is pending any more. */
export function profileRestored(): void {
  step = null;
  needsCalibration = false;
  needsFreeSlot = false;
}

/** True when this message answers an onboarding question (or asks to redo one). */
export function routeToOnboarding(text: string): boolean {
  if (!email) return false;
  const t = normalize(text);
  return step !== null || SLEEP_COMMAND.test(t) || FREE_SLOT_COMMAND.test(t) || CALIBRATE_COMMAND.test(t);
}

function* say(text: string): Generator<InferenceChunk> {
  yield { type: "token", value: text };
}

/** Asks the free-time question (its buttons come from onboardingQuickReplies). */
function* askFreeSlot(text: string): Generator<InferenceChunk> {
  yield* say(text);
}

/** "Parar" during "configurar sono": nothing was saved yet, the hours in force stay. */
async function* keepSleep(signal?: AbortSignal): AsyncGenerator<InferenceChunk> {
  step = null;
  const { sono } = await profileService.get(email!, signal);
  yield* say(
    sono
      ? `Tudo bem, mantive seu horário de sono: dormir às **${sono.dormir}** e acordar às **${sono.acordar}**.`
      : "Tudo bem, nada foi alterado.",
  );
}

async function* answerSleep(
  current: Extract<Step, { kind: "sleep" }>,
  text: string,
  signal?: AbortSignal,
): AsyncGenerator<InferenceChunk> {
  if (current.canStop && STOP.test(normalize(text))) {
    yield* keepSleep(signal);
    return;
  }
  const { valor: sleep, opcoes } = await profileService.interpretDetailed(text, "dormir", signal);
  if (opcoes && opcoes.length > 1) {
    // "10" may be 10h or 22h: never guess the bedtime, ask with one button per reading.
    const choices = opcoes.map(unambiguousTime);
    step = { kind: "sleep", canStop: current.canStop, choices };
    yield* say(`Você dorme às **${choices[0]}** ou às **${choices[1]}**?`);
    return;
  }
  if (typeof sleep !== "string") {
    step = { kind: "sleep", canStop: current.canStop };
    yield* say(`Não consegui entender esse horário. ${ASK_SLEEP}`);
    return;
  }
  step = { kind: "wake", sleep, canStop: current.canStop };
  yield* say(`Anotado: você dorme às **${sleep}**. ${ASK_WAKE}`);
}

async function* answerWake(
  current: Extract<Step, { kind: "wake" }>,
  text: string,
  signal?: AbortSignal,
): AsyncGenerator<InferenceChunk> {
  if (current.canStop && STOP.test(normalize(text))) {
    yield* keepSleep(signal);
    return;
  }
  const { sleep } = current;
  const wake = await profileService.interpret(text, "acordar", signal);
  if (typeof wake !== "string") {
    yield* say(`Não consegui entender esse horário. ${ASK_WAKE}`);
    return;
  }
  try {
    await profileService.saveSleep(email!, { dormir: sleep, acordar: wake }, signal);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 422) throw error;
    step = { kind: "sleep", canStop: current.canStop };
    yield* say(`${error.message}\n\n${ASK_SLEEP}`);
    return;
  }
  const saved =
    `Pronto, salvei na sua conta: você dorme das **${sleep}** às **${wake}** (${sleepHours(sleep, wake)} h). ` +
    "Não vou marcar nada nesse período.";
  if (needsFreeSlot) {
    step = { kind: "free_slot", thenCalibrate: needsCalibration, canStop: current.canStop };
    yield* askFreeSlot(`${saved}\n\n${askFreeSlotText()}`);
    return;
  }
  if (!needsCalibration) {
    step = null;
    yield* say(`${saved} Para mudar depois, é só escrever **configurar sono**.`);
    return;
  }
  yield* say(`${saved}\n\n${await startCalibration(true, signal)}`);
}

function formatMinutes(minutes: number): string {
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours}h${String(rest).padStart(2, "0")}` : `${hours}h`;
}

async function* answerFreeSlot(
  current: Extract<Step, { kind: "free_slot" }>,
  text: string,
  signal?: AbortSignal,
): AsyncGenerator<InferenceChunk> {
  const t = normalize(text);
  let saved: string;

  if (SKIP.test(t) || STOP.test(t)) {
    // Nothing is saved, so the value in force stays: 30 min for an account that never chose one,
    // or what the user chose before (when the question came from "configurar hora livre").
    const { min_free_slot_minutes: current } = await profileService.get(email!, signal);
    saved = needsFreeSlot
      ? `Tudo bem, vou considerar **${formatMinutes(current)}** (padrão) como hora livre.`
      : `Tudo bem, mantive sua hora livre em **${formatMinutes(current)}**.`;
    saved += " Para mudar, escreva **configurar hora livre**.";
  } else {
    const minutes = await profileService.interpret(text, "minutos", signal);
    if (typeof minutes !== "number") {
      yield* askFreeSlot(`Não entendi esse tempo. ${askFreeSlotText()}`);
      return;
    }
    try {
      const profile = await profileService.saveFreeSlot(email!, minutes, signal);
      needsFreeSlot = false;
      saved =
        `Anotado: só vou considerar livres as brechas de pelo menos **${formatMinutes(profile.min_free_slot_minutes)}** ` +
        "na sua agenda. Para mudar, escreva **configurar hora livre**.";
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 422) throw error;
      yield* askFreeSlot(`${error.message}\n\n${askFreeSlotText()}`);
      return;
    }
  }

  if (current.thenCalibrate && needsCalibration) {
    yield* say(`${saved}\n\n${await startCalibration(true, signal)}`);
    return;
  }
  step = null;
  yield* say(saved);
}

/**
 * What holds when a calibration ends without saving (stopped, or too few answers): nothing
 * changed, so the value in force stays. 60 min for an account that never calibrated, or the
 * user's previous calibration (or the restored default) when recalibrating.
 */
async function keptCalibration(signal?: AbortSignal): Promise<string> {
  const profile = await profileService.get(email!, signal);
  const minutes = profile.minutos_por_story_point;
  return profile.calibracao
    ? `Mantive seu tempo atual de **${minutes} min** por story point.`
    : `Até você calibrar, cada story point vale **${minutes} min**.`;
}

async function* answerCalibration(
  current: Extract<Step, { kind: "calibration" }>,
  text: string,
  signal?: AbortSignal,
): AsyncGenerator<InferenceChunk> {
  const t = normalize(text);
  if (STOP.test(t) && current.firstRun) {
    // First run: the calibration must be answered (no "Parar"); the minimum is small.
    yield* say(
      `Para estimar seus tempos preciso de pelo menos **${MIN_CALIBRATION_ANSWERS} respostas** nesta primeira calibração. ` +
        "Se não souber esta, use **Pular**.\n\n" +
        question(current),
    );
    return;
  }
  if (STOP.test(t)) {
    step = null;
    yield* say(
      `Tudo bem! ${await keptCalibration(signal)} Quando quiser, escreva **calibrar**. ${BACK_TO_WORK}`,
    );
    return;
  }

  if (SKIP.test(t) && !canSkip(current)) {
    const missing = missingAnswers(current);
    yield* say(
      `Esta não pode ser pulada: ${missing === 1 ? "falta 1 resposta" : `faltam ${missing} respostas`} ` +
        `para o mínimo de ${MIN_CALIBRATION_ANSWERS} e não sobram perguntas suficientes. ` +
        "Dê sua melhor estimativa (ex.: 2h, 90 min, 1 dia).\n\n" +
        question(current),
    );
    return;
  }

  current.unitFor = undefined;
  let minutes: number | null = null;
  if (!SKIP.test(t)) {
    const { valor: value, sem_unidade: bare } = await profileService.interpretDetailed(text, "duracao", signal);
    if (bare !== undefined) {
      // "10" may be minutes, hours or days: ask instead of guessing.
      current.unitFor = bare;
      const n = String(bare).replace(".", ",");
      yield* say(
        `**${n}** o quê? Escolha a unidade ou responda com ela (ex.: **${n} min**, **${n} horas**, **${n} dias**). ` +
          "Um dia conta como 8 horas de trabalho.",
      );
      return;
    }
    if (typeof value !== "number") {
      yield* say(
        "Não entendi esse tempo. Responda algo como **2h**, **45 min**, **1 dia** ou **pular**.\n\n" +
          question(current),
      );
      return;
    }
    minutes = value;
  }
  current.answers.push(minutes);

  if (current.answers.length < current.questions.length) {
    yield* say(question(current));
    return;
  }

  step = null;
  try {
    await profileService.saveCalibration(current.answers, signal);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 422) throw error;
    yield* say(`${error.message} ${await keptCalibration(signal)} Escreva **calibrar** para tentar de novo.`);
    return;
  }
  needsCalibration = false;
  const profile = await profileService.get(email!, signal);
  const calibrated =
    `Calibrado! Para você, cada story point vale cerca de **${profile.minutos_por_story_point} min** de trabalho. ` +
    "Vou usar isso para estimar e encaixar suas tarefas na agenda.";
  yield* say(current.firstRun ? `${calibrated}\n\n${WHAT_I_DO}` : `${calibrated} ${BACK_TO_WORK}`);
}

export async function* onboardingStream(text: string, signal?: AbortSignal): AsyncGenerator<InferenceChunk> {
  const t = normalize(text);
  if (SLEEP_COMMAND.test(t)) {
    step = { kind: "sleep", canStop: true };
    yield* say(ASK_SLEEP);
  } else if (FREE_SLOT_COMMAND.test(t)) {
    step = { kind: "free_slot", thenCalibrate: false, canStop: true };
    yield* askFreeSlot(askFreeSlotText());
  } else if (CALIBRATE_COMMAND.test(t)) {
    yield* say(await startCalibration(false, signal));
  } else if (step?.kind === "sleep") yield* answerSleep(step, text, signal);
  else if (step?.kind === "wake") yield* answerWake(step, text, signal);
  else if (step?.kind === "free_slot") yield* answerFreeSlot(step, text, signal);
  else if (step?.kind === "calibration") yield* answerCalibration(step, text, signal);
  // Whatever question is open now: its quick answers ("15 min"…, "Pular") and, when it can be
  // left, the "Parar" button.
  const options = onboardingQuickReplies();
  if (options) yield { type: "quick_replies", options };
  if (stoppable(step)) yield { type: "stop_option" };
}
