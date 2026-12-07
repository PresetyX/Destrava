/**
 * First-run questions in the chat, before any request goes to the agents:
 *
 *   1. Sleep: when the user goes to sleep and wakes up. Saved on the account (PUT /perfil/sono);
 *      the backend never schedules anything in that window.
 *   1b. Fixed times besides sleep (class, work, gym): a card with days of the week and time
 *      ranges (PUT /perfil/horarios-fixos). They live only in Destrava, not on Google Calendar;
 *      the Supervisor warns when an event overlaps them. "Não tenho" saves an empty list.
 *      Editable later with the "Horários fixos" menu option ("configurar horários fixos").
 *   2. Free time ("hora livre"): the shortest gap in the calendar that is worth a task
 *      (15, 30, 45, 60 min or any value from 10 to 240). Saved on the account
 *      (PUT /perfil/hora-livre); smaller gaps are never offered to the planner.
 *      Accounts that never answered it keep the backend default of 30 min.
 *   3. Story-point calibration: how long the user would take for each sample task of
 *      GET /calibracao (known story points). The backend turns the answers into the user's
 *      minutes per story point, used for every estimate from then on.
 *
 * Answers are free text ("11 da noite", "1h30", "não sei") read by the backend
 * (POST /perfil/interpretar). "configurar sono", "configurar hora livre" and "calibrar"
 * restart a step later on. Those reconfigurations show a "Parar" button that leaves the question
 * without changing anything. The first-run questions have none.
 *
 * Every calibration question has "Não sei" and "Pular" buttons (both do the same): that answer is
 * sent as null and the backend uses the dataset default for that task (its story points x 60 min).
 * There is no minimum: the calibration can end with no answer at all.
 *
 * Calibration and free time ask the unit instead of guessing: "10" (minutes, hours or days?) and
 * "2:20" (2h20 or 2 min e 20 s?) come back as buttons that can only be read one way.
 */
import type { FixedBlock } from "@/lib/types";
import { ApiError } from "./http";
import type { InferenceChunk } from "./inference-service";
import {
  type CalibrationQuestionDto,
  type InterpretDto,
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
  /** Answered on the card, not by text. `firstRun`: part of the first-run questions. */
  | { kind: "fixed_blocks"; firstRun: boolean }
  /**
   * `thenCalibrate`: part of the first-run flow, calibration comes next.
   * `unitChoices`: the last answer had no unit ("30", "1:30"): buttons "30 min", "30 horas".
   */
  | { kind: "free_slot"; thenCalibrate: boolean; canStop: boolean; unitChoices?: string[] }
  | {
      kind: "calibration";
      questions: CalibrationQuestionDto[];
      answers: (number | null)[];
      /** First-run calibration: no "Parar", only "Não sei" and "Pular" (every answer may be skipped). */
      firstRun: boolean;
      /** The last answer had no unit ("10", "2:20"): buttons "10 min", "10 horas", "10 dias". */
      unitChoices?: string[];
    };

type Calibration = Extract<Step, { kind: "calibration" }>;

let account: { email: string; name: string } | null = null;
let email: string | null = null;
let step: Step | null = null;
/** Calibration still missing after the sleep step. */
let needsCalibration = false;
/** The account never chose its "hora livre" (the backend uses 30 min meanwhile). */
let needsFreeSlot = false;
/** The account never answered the fixed-times question (asked after the sleep step). */
let needsFixedBlocks = false;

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
const FIXED_COMMAND =
  /\b(configurar|mudar|alterar|trocar|ajustar|editar|redefinir)\b.*\bhorarios? fixos?\b|^horarios? fixos?$/;
const CALIBRATE_COMMAND = /^(calibrar|recalibrar|refazer (a )?calibracao|calibrar story points?)\b/;

const ASK_SLEEP =
  "**Que horas você costuma dormir?** (ex.: 23h, meia-noite, 1 da manhã)";
const ASK_WAKE = "**E que horas você costuma acordar?** (ex.: 7h, 6:30, 8 da manhã)";
const ASK_FIXED =
  "**Tem algum horário fixo em que você não pode, fora o sono?** Por exemplo, aulas, trabalho ou academia.\n\n" +
  "Adicione no cartão abaixo os dias e os horários. Eles ficam salvos só aqui no Destrava, **não são criados no " +
  "seu Google Agenda**; quando um evento cair em um deles, eu aviso antes de agendar. Se não tiver, clique em **Não tenho**.";
const ASK_FIXED_EDIT =
  "Estes são os seus **horários fixos** (salvos só aqui no Destrava, não no seu Google Agenda). " +
  "Adicione, edite ou remova no cartão abaixo e clique em **Salvar horários**.";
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
  "Pelo chat eu consigo:",
  "- **Planejar** um projeto até o prazo, dividido em etapas",
  "- **Visualizar** sua agenda e seus horários livres: \"Quais horários livres eu tenho amanhã?\"",
  "- **Agendar** compromissos (com dia e horário de início e fim): \"Marque estudar cálculo amanhã das 14h às 16h\"",
  "- **Editar** ou **excluir** eventos: \"Mude a reunião de sexta para das 16h às 17h\"",
  "",
  "Para ver tudo o que eu faço, abra o menu da sua conta (sua foto, no canto superior direito) e clique em **Funcionalidades**.",
  "",
  "Quer começar por um projeto? Conte onde ele roda, as funcionalidades e as tecnologias, por exemplo:",
  "",
  '> "Quero criar um app de receitas para celular em React Native, com backend em Node.js e banco PostgreSQL: cadastro e login, busca de receitas por ingrediente, favoritos e lista de compras. Prazo de 3 semanas."',
  "",
  "**Tudo pronto! Pode me falar o que você quer 👇**",
].join("\n");

/** After a reconfiguration ("calibrar"): back to whatever the user was doing. */
const BACK_TO_WORK = "Já pode voltar a planejar projetos ou ver, agendar, editar e excluir eventos pelo chat.";

/**
 * Calibration answers for "I can't tell": both are sent as null and the backend uses the dataset
 * default. "Pular" is there too so nobody has to admit not knowing.
 */
const SKIP_LABELS = ["Não sei", "Pular"];

function sleepHours(sleep: string, wake: string): string {
  const toMinutes = (hhmm: string) => {
    const [h, m] = hhmm.split(":").map(Number);
    return h * 60 + m;
  };
  const minutes = (toMinutes(wake) - toMinutes(sleep) + 24 * 60) % (24 * 60);
  return (Math.round((minutes / 60) * 10) / 10).toLocaleString("pt-BR");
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
    "Quanto tempo você levaria para fazer isso? (ex.: 2h, 90 min, 1 dia, ou **Não sei** / **Pular**)",
  ].join("\n");
}

/** `firstRun`: part of the first-run questions ("Não sei" and "Pular"); false for "calibrar" (also "Parar"). */
async function startCalibration(firstRun: boolean, signal?: AbortSignal): Promise<string> {
  const questions = await profileService.calibrationQuestions(signal);
  const current: Calibration = { kind: "calibration", questions, answers: [], firstRun };
  step = current;
  const leave = firstRun ? "" : " Para sair sem mudar nada, use o botão **Parar**.";
  return [
    `Agora, ${questions.length} perguntas rápidas para eu calibrar quanto tempo **você** leva por story point. ` +
      "Para cada tarefa, diga quanto tempo levaria trabalhando nela sozinho. " +
      `Se não souber ou preferir não responder alguma, use **Não sei** ou **Pular**: eu uso um tempo padrão para aquela tarefa.${leave}`,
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
  // Asked only right after the sleep step of a new account: accounts configured before this
  // question existed are not interrupted (they can use "Horários fixos" in the menu).
  needsFixedBlocks = !profile.sono && !profile.horarios_fixos_configurado;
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
  if (!current || current.kind === "fixed_blocks") return false;
  return current.kind === "calibration" ? !current.firstRun : current.canStop;
}

/** Whether the greeting's question shows the "Parar" button. */
export function onboardingCanStop(): boolean {
  return stoppable(step);
}

/** Buttons for the question that is open right now (shown under the greeting), if any. */
export function onboardingQuickReplies(): string[] | undefined {
  if (step?.kind === "free_slot") return [...(step.unitChoices ?? FREE_SLOT_OPTIONS)];
  if (step?.kind === "sleep" && step.choices) return [...step.choices];
  if (step?.kind === "calibration") return [...(step.unitChoices ?? []), ...SKIP_LABELS];
  return undefined;
}

/**
 * The unit question for a duration that can be read more than one way, or null when there is no
 * doubt. Each button goes back to /perfil/interpretar and is read without doubt:
 *   "10"   -> "**10** o quê?"                 ["10 min", "10 horas", "10 dias"]
 *   "2:20" -> "2 horas e 20 minutos ou ...?"  ["2h20", "2 min e 20 s"]
 * `withDays`: calibration offers days (8 h of work); free time does not.
 */
function unitQuestion(read: InterpretDto, withDays: boolean): { text: string; choices: string[] } | null {
  if (read.sem_unidade !== undefined) {
    const n = String(read.sem_unidade).replace(".", ",");
    const choices = [`${n} min`, `${n} horas`, ...(withDays ? [`${n} dias`] : [])];
    return {
      text:
        `**${n}** o quê? Escolha a unidade ou responda com ela (ex.: ${choices.map((c) => `**${c}**`).join(", ")}).` +
        (withDays ? " Um dia conta como 8 horas de trabalho." : ""),
      choices,
    };
  }
  if (read.relogio) {
    const [a, b] = read.relogio;
    const clock = `${a}:${String(b).padStart(2, "0")}`;
    // The same "a:b" read as hours:minutes and as minutes:seconds.
    const unit = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
    const [hours, minutes, seconds] = [unit(a, "hora", "horas"), unit(b, "minuto", "minutos"), unit(b, "segundo", "segundos")];
    const asHours =
      a === 0 ? [`${b} min`, minutes] : b === 0 ? [`${a}h`, hours] : [`${a}h${String(b).padStart(2, "0")}`, `${hours} e ${minutes}`];
    const asMinutes =
      a === 0
        ? [`${b} s`, seconds]
        : b === 0
          ? [`${a} min`, unit(a, "minuto", "minutos")]
          : [`${a} min e ${b} s`, `${unit(a, "minuto", "minutos")} e ${seconds}`];
    return {
      text: `**${clock}** quer dizer **${asHours[1]}** ou **${asMinutes[1]}**? Escolha uma opção ou responda com a unidade.`,
      choices: [asHours[0], asMinutes[0]],
    };
  }
  return null;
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
  needsFixedBlocks = false;
}

/** After "Restaurar padrões": any half-answered question is dropped, nothing is pending any more. */
export function profileRestored(): void {
  step = null;
  needsCalibration = false;
  needsFreeSlot = false;
  needsFixedBlocks = false;
}

/** True when this message answers an onboarding question (or asks to redo one). */
export function routeToOnboarding(text: string): boolean {
  if (!email) return false;
  const t = normalize(text);
  return (
    step !== null ||
    SLEEP_COMMAND.test(t) ||
    FREE_SLOT_COMMAND.test(t) ||
    FIXED_COMMAND.test(t) ||
    CALIBRATE_COMMAND.test(t)
  );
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
  if (needsFixedBlocks && !current.canStop) {
    step = { kind: "fixed_blocks", firstRun: true };
    yield* say(`${saved}\n\n${ASK_FIXED}`);
    yield { type: "fixed_blocks_request", request: { mode: "setup", blocks: [] } };
    return;
  }
  yield* nextFirstRunStep(saved, current.canStop, signal);
}

/** First-run questions after sleep (and fixed times): free time, then calibration, then done. */
async function* nextFirstRunStep(saved: string, canStop: boolean, signal?: AbortSignal): AsyncGenerator<InferenceChunk> {
  if (needsFreeSlot) {
    step = { kind: "free_slot", thenCalibrate: needsCalibration, canStop };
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
    current.unitChoices = undefined;
    const read = await profileService.interpretDetailed(text, "minutos", signal);
    const unit = unitQuestion(read, false);
    if (unit) {
      // "30" or "1:30": minutes or hours? Ask instead of guessing.
      current.unitChoices = unit.choices;
      yield* say(unit.text);
      return;
    }
    const minutes = read.valor;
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
    // First run: no "Parar", but nothing blocks either: "Não sei" moves on with the default time.
    yield* say(`Se não souber responder, use **Não sei** ou **Pular**: eu uso um tempo padrão.\n\n${question(current)}`);
    return;
  }
  if (STOP.test(t)) {
    step = null;
    yield* say(
      `Tudo bem! ${await keptCalibration(signal)} Quando quiser, escreva **calibrar**. ${BACK_TO_WORK}`,
    );
    return;
  }

  current.unitChoices = undefined;
  let minutes: number | null = null;
  if (!SKIP.test(t)) {
    const read = await profileService.interpretDetailed(text, "duracao", signal);
    const unit = unitQuestion(read, true);
    if (unit) {
      // "10" (minutes, hours or days?) or "2:20" (2h20 or 2 min e 20 s?): ask instead of guessing.
      current.unitChoices = unit.choices;
      yield* say(unit.text);
      return;
    }
    const value = read.valor;
    if (typeof value !== "number") {
      yield* say(
        "Não entendi esse tempo. Responda algo como **2h**, **45 min**, **1 dia** ou use **Não sei** / **Pular**.\n\n" +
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
  const answered = current.answers.filter((minutes) => minutes !== null).length;
  const calibrated =
    (answered === 0
      ? `Calibrado com o tempo padrão: cada story point vale **${profile.minutos_por_story_point} min** de trabalho. ` +
        "Quando quiser ajustar ao seu ritmo, escreva **calibrar**."
      : `Calibrado! Para você, cada story point vale cerca de **${profile.minutos_por_story_point} min** de trabalho.`) +
    " Vou usar isso para estimar e encaixar suas tarefas na agenda.";
  yield* say(current.firstRun ? `${calibrated}\n\n${WHAT_I_DO}` : `${calibrated} ${BACK_TO_WORK}`);
  // End of the initial profile setup: the guided tour of the interface opens.
  if (current.firstRun) yield { type: "start_tutorial" };
}

/**
 * The fixed-times card was answered: `blocks` to save (possibly edited), or null for
 * "Não tenho" (first run: saves an empty list) / "Cancelar" (menu: keeps what was saved).
 */
export async function* fixedBlocksAnswered(blocks: FixedBlock[] | null, signal?: AbortSignal): AsyncGenerator<InferenceChunk> {
  const current = step;
  if (current?.kind !== "fixed_blocks" || !email) {
    yield* say("Esse cartão era de uma configuração anterior. Para mudar seus horários fixos, use **Horários fixos** no menu da conta.");
    return;
  }
  if (blocks === null && !current.firstRun) {
    step = null;
    yield* say("Tudo bem, mantive seus horários fixos como estavam.");
    return;
  }
  const toSave = blocks ?? [];
  try {
    await profileService.saveFixedBlocks(email, toSave, signal);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 422) throw error;
    // Invalid block: the card comes back with what the user had filled in.
    yield* say(`${error.message} Ajuste no cartão abaixo.`);
    yield { type: "fixed_blocks_request", request: { mode: current.firstRun ? "setup" : "edit", blocks: toSave } };
    return;
  }
  const saved = toSave.length
    ? "Anotado! Quando um evento cair em um desses horários, eu aviso antes de agendar. Eles ficam salvos só aqui " +
      "no Destrava, não no seu Google Agenda. Para mudar depois, use **Horários fixos** no menu da conta."
    : "Tudo bem, sem horários fixos. Se precisar, adicione depois em **Horários fixos** no menu da conta.";
  if (!current.firstRun) {
    step = null;
    yield* say(`${saved} ${BACK_TO_WORK}`);
    return;
  }
  needsFixedBlocks = false;
  yield* nextFirstRunStep(saved, false, signal);
  yield* tail();
}

/** Buttons of whatever question is open now: quick answers and, when it can be left, "Parar". */
function* tail(): Generator<InferenceChunk> {
  const options = onboardingQuickReplies();
  if (options) yield { type: "quick_replies", options };
  if (stoppable(step)) yield { type: "stop_option" };
}

export async function* onboardingStream(text: string, signal?: AbortSignal): AsyncGenerator<InferenceChunk> {
  const t = normalize(text);
  if (FIXED_COMMAND.test(t)) {
    step = { kind: "fixed_blocks", firstRun: false };
    const profile = await profileService.get(email!, signal);
    yield* say(ASK_FIXED_EDIT);
    yield { type: "fixed_blocks_request", request: { mode: "edit", blocks: profile.horarios_fixos ?? [] } };
    return;
  }
  if (step?.kind === "fixed_blocks") {
    // The chat is blocked while the card waits; a typed answer just points back to it.
    yield* say("Responda no cartão de **Horários fixos** acima.");
    return;
  }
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
  // Whatever question is open now: its quick answers ("15 min"…, "Não sei") and, when it can be
  // left, the "Parar" button.
  yield* tail();
}
