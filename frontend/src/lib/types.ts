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
  syncStatus: SyncStatus;
  updatedAt: string;
  /** Goal this slot belongs to when it was scheduled by an AI plan; absent for manual events. */
  planGoal?: string;
  /** The student confirmed this plan step as done. The event stays on the calendar. */
  completed?: boolean;
  /** Minutes the student said they spent on a completed step. */
  spentMinutes?: number;
}

export type CalendarEventInput = Pick<
  CalendarEvent,
  "title" | "description" | "start" | "end" | "location"
>;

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

/** Texts of the yes/no buttons when "Sim" and "Não" would not say what happens. */
export interface ConfirmationLabels {
  yes: string;
  no: string;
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
  /** A yes/no question asked in this turn: "pending" shows the Sim and Não buttons. */
  confirmation?: "pending" | "answered";
  /** Custom texts for the yes/no buttons (default: Sim / Não). */
  confirmationLabels?: ConfirmationLabels;
  /** Busy all-day days to release for the plan; answered with the day picker, not Sim/Não. */
  allDayRequest?: AllDayRequest;
  /** Days the user released on the day picker ([] = none). */
  allDayChoice?: string[];
  /** Suggested answers shown as buttons under the latest message; a click sends the text. */
  quickReplies?: string[];
  /** The question can be left without changing anything: shows the "Parar" button. */
  canStop?: boolean;
}
