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
  /** Step this one depends on; 0 when it can start right away. */
  dependsOn: number;
  /** Effort estimated by the backend neural network. */
  storyPoints: number;
  /** Work time: story points x the user's calibrated minutes per story point (60 by default). */
  estimatedMinutes?: number;
}

export interface ProjectPlan {
  /** What the user asked to plan, as sent to the backend. */
  description: string;
  /** Deadline as YYYY-MM-DD. */
  deadline: string;
  tasks: ProjectTask[];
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
  /** Suggested answers shown as buttons under the latest message; a click sends the text. */
  quickReplies?: string[];
  /** The question can be left without changing anything: shows the "Parar" button. */
  canStop?: boolean;
}
