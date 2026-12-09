export type ModelId = "gemma-2b" | "gemma-4-26b-a4b-q4_0" | "gemma-4-12b-sfp8";

export type ModelRuntime = "local" | "cloud";

export interface ModelOption {
  id: ModelId;
  /** Full name shown in the dropdown list. */
  name: string;
  /** Compact name shown on the collapsed trigger. */
  shortName: string;
  description: string;
  runtime: ModelRuntime;
}

export interface User {
  id: string;
  name: string;
  email: string;
  avatarUrl?: string;
}

/** What the user accepted in the pre-auth modal; sent along with the OAuth request. */
export interface ConsentRecord {
  termsAccepted: boolean;
  calendarAccessAccepted: boolean;
  termsVersion: string;
  acceptedAt: string;
}

export type SyncStatus = "synced" | "pending" | "error";

export interface CalendarEvent {
  id: string;
  title: string;
  description: string;
  /** ISO 8601 with offset. */
  start: string;
  /** ISO 8601 with offset. */
  end: string;
  location: string;
  /** Link to the event on Google Calendar, when the backend provides one. */
  link?: string;
  /** RFC 5545 recurrence lines from Google Calendar, when available. */
  recurrence?: string[];
  syncStatus: SyncStatus;
  updatedAt: string;
  /** Goal this slot belongs to when it was scheduled by an AI plan; absent for manual events. */
  planGoal?: string;
  /** The student confirmed this plan step as done. The event stays on the calendar. */
  completed?: boolean;
  /** Minutes the student said they spent on a completed step. */
  spentMinutes?: number;
}

/** What the congratulations screen shows after a plan step is marked as done. */
export interface TaskAchievement {
  /** Story points the network estimated for this step, when known. */
  storyPoints: number | null;
  /** Sessions (calendar events) of the same project already done, when the step belongs to a project. */
  progress: { done: number; total: number } | null;
}

export type CalendarEventInput = Pick<
  CalendarEvent,
  "title" | "description" | "start" | "end" | "location"
> & Pick<CalendarEvent, "recurrence">;

export type CalendarActionType = "created" | "updated" | "deleted";

/** A calendar mutation performed by the AI, rendered as an inline card in the thread. */
export interface CalendarAction {
  type: CalendarActionType;
  eventId: string;
  /** Event state at the time of the action; fallback when the live event is gone. */
  snapshot: CalendarEvent;
}

/** One step of a project plan returned by the backend planner (POST /projetos). */
export interface ProjectTask {
  step: number;
  title: string;
  goal: string;
  deliverables: string;
  demo: string;
  /**
   * Steps that must be done before this one starts ([] = can start right away, in any order).
   * Starts as the planner's guess; the user edits it on the plan card before scheduling.
   * Plans saved before this was a list hold a single number (0 = none): read it with
   * taskDependencies().
   */
  dependsOn: number[];
  /** The planner's (LLM) guess, kept so the card can go back to it. */
  suggestedDependsOn?: number[];
  /** Effort estimated by the backend neural network. */
  storyPoints: number;
  /** Work time: story points x the user's calibrated minutes per story point (60 by default). */
  estimatedMinutes?: number;
}

/** Dependencies of a task as a sorted list, also for plans saved with a single number. */
export function taskDependencies(task: ProjectTask): number[] {
  const value = task.dependsOn as number[] | number | undefined;
  if (Array.isArray(value)) return [...value].sort((a, b) => a - b);
  return typeof value === "number" && value > 0 ? [value] : [];
}

export interface ProjectPlan {
  /** What the user asked to plan, as sent to the backend. */
  description: string;
  /** Deadline as YYYY-MM-DD. */
  deadline: string;
  tasks: ProjectTask[];
}

export type DeadlineClass = "tranquilo" | "corrido" | "impossivel";

/** A day marked as busy all day on Google Calendar (trip, holiday...). */
export interface BusyDay {
  /** YYYY-MM-DD. */
  date: string;
  /** Titles of the all-day events on that day. */
  events: string[];
}

/** The planner found all-day busy days before the deadline: the user picks which ones can take steps. */
export interface AllDayRequest {
  days: BusyDay[];
  /** Deadline class keeping every busy day free of steps. */
  respecting: DeadlineClass;
  /** Deadline class using every busy day. */
  releasingAll: DeadlineClass;
}

export type MessageRole = "user" | "assistant";
export type MessageStatus = "streaming" | "done" | "error";

export interface ChatMessage {
  id: string;
  role: MessageRole;
  content: string;
  createdAt: string;
  status: MessageStatus;
  modelId?: ModelId;
  /** Calendar mutations performed by the AI in this turn (a plan touches many slots). */
  calendarActions?: CalendarAction[];
  /** True when the AI declined a direct command and points the user to the manual panel. */
  suggestsManualPanel?: boolean;
  /** Project plan produced by the backend planner in this turn. */
  projectPlan?: ProjectPlan;
  /** Progress note shown while the reply is still empty (long backend calls). */
  statusText?: string;
  /** The request was settled in this turn: the next message starts a new conversation. */
  endsConversation?: boolean;
  /** Labels of the yes/no buttons ("Confirmar plano" / "Cancelar plano"); default Sim / Não. */
  confirmationLabels?: ConfirmationLabels;
  /** A yes/no question asked in this turn: "pending" shows the Sim and Não buttons. */
  confirmation?: "pending" | "answered";
  /** Busy all-day days to release for the plan; answered with the day picker, not Sim/Não. */
  allDayRequest?: AllDayRequest;
  /** Days the user released on the day picker ([] = none). */
  allDayChoice?: string[];
  /** Suggested answers shown as buttons under the latest message; a click sends the text. */
  quickReplies?: string[];
  /** The question can be left without changing anything: shows the "Parar" button. */
  canStop?: boolean;
  /**
   * Editable confirmation card (view, create, edit, delete): replaces the Sim and Não buttons.
   * `answer` records the click once `confirmation` is "answered".
   */
  confirmationForm?: ConfirmationForm & { answer?: { confirmed: boolean; values?: ConfirmationValues } };
  /** Fixed-times card; "pending" blocks the chat until it is saved or skipped. */
  fixedBlocks?: FixedBlocksRequest & { status: "pending" | "saved" | "skipped"; saved?: FixedBlock[] };
  /** Deadline form shown before planning a project (date field with a calendar). */
  deadlineRequest?: DeadlineRequest & {
    /** "pending" blocks the chat until the date is sent or the planning is cancelled. */
    status: "pending" | "confirmed" | "cancelled";
    /** YYYY-MM-DD sent to the planner. */
    confirmed?: string;
  };
}

/**
 * Editable confirmation card the Supervisor shows before acting (POST /chat/stream "pedir_formulario").
 * Times are ISO strings in the project time zone ("2026-12-03T14:00:00-03:00"); the card edits
 * their wall-clock date and time. "aviso": why the values sent before did not work.
 */
/** An event of the calendar that already takes part of the chosen time. */
export interface OverlappingEvent {
  titulo: string;
  inicio: string;
  fim: string;
  /** A fixed time of the profile (class, work...), which is not on Google Calendar. */
  fixo?: boolean;
}

/**
 * Fixed busy time besides sleep (class, work, gym), kept in the profile and not on Google Calendar.
 * `dias`: 0 = Monday ... 6 = Sunday. An end before the start crosses midnight (22:00 to 06:00).
 */
export interface FixedBlock {
  nome?: string;
  dias: number[];
  inicio: string;
  fim: string;
}

/** Fixed-times card in the chat: the first-run question ("setup") or the menu option ("edit"). */
export interface FixedBlocksRequest {
  mode: "setup" | "edit";
  blocks: FixedBlock[];
}

export type ConfirmationForm =
  | { acao: "visualizar"; tipo: "livres" | "eventos" | "conflitos"; inicio: string; fim: string; aviso?: string | null }
  | {
      acao: "criar";
      titulo: string;
      inicio: string;
      fim: string;
      aviso?: string | null;
      /** Events overlapping the time: a warning, the user may still schedule. */
      sobreposicoes?: OverlappingEvent[];
      /** Human-readable recurrence summary, when creating a recurring event. */
      resumo_recurrence?: string | null;
      /** Editable recurrence controls for daily, weekly, or monthly events. */
      recurrence_config?: RecurrenceConfirmationConfig;
    }
  | {
      acao: "editar";
      evento: { titulo: string; inicio: string; fim: string };
      /** Only when the edit changes the time: then the card has date and time fields. */
      inicio?: string;
      fim?: string;
      sobreposicoes?: OverlappingEvent[];
      /** Other changes (title, description, place), shown as text. */
      alteracoes?: { titulo?: string; descricao?: string; local?: string };
      /** Human-readable recurrence change, when changing the event's recurrence. */
      resumo_recurrence?: string;
      /** Editable recurrence controls for daily, weekly, or monthly events. */
      recurrence_config?: RecurrenceConfirmationConfig;
      /** Recurring event: which occurrences change (same options as deleting). */
      escopo_edicao?: "ocorrencia" | "todas" | "esta_e_seguintes";
      aviso?: string | null;
    }
  | {
      acao: "excluir";
      evento: { titulo: string; inicio: string; fim: string };
      escopo_exclusao?: "ocorrencia" | "todas" | "esta_e_seguintes";
      aviso?: string | null;
    }
  /**
   * Before editing or deleting: which event to look for ("Vou procurar o evento X no dia Y às H").
   * `data`: YYYY-MM-DD; `hora`: HH:MM or null (the whole day).
   */
  | {
      acao: "buscar";
      operacao: "editar" | "excluir";
      titulo: string;
      data: string;
      hora?: string | null;
      aviso?: string | null;
    };

/** Text of the yes and no buttons of a question. */
export interface ConfirmationLabels {
  yes: string;
  no: string;
}

export interface RecurrenceConfirmationConfig {
  frequency: "DAILY" | "WEEKLY" | "MONTHLY";
  interval: number;
  weekdays: ("MO" | "TU" | "WE" | "TH" | "FR" | "SA" | "SU")[];
  until: string | null;
}

/**
 * Values chosen on the card, without time zone: a period ("2026-12-03T14:00" to "...T15:00"),
 * optional recurrence controls, or, on the search card, a day and optional time.
 */
export type ConfirmationValues =
  | {
      inicio: string;
      fim: string;
      recurrence_config?: RecurrenceConfirmationConfig;
    }
  | { data: string; hora: string };

/** Deadline form for a project: the planner only runs with the date confirmed here. */
export interface DeadlineRequest {
  /** Only the form still waiting (this id) can send its date. */
  id: string;
  /** YYYY-MM-DD read from the description; pre-fills the field. */
  detected: string | null;
  /** Why the field is empty although a date was written (it already passed, it does not exist). */
  notice?: string | null;
}
