/**
 * Wire types mirroring the backend JSON contract (docs/contrato.md, `RespostaAgente`
 * in destrava/core/models.py). Field names stay in Portuguese because that is what
 * the agents send; the mappers below translate to the frontend domain types.
 *
 * Optional event fields are included when the Google Calendar response provides
 * them; recurrence is absent on single events and recurring instances.
 */
import type { CalendarEvent, CalendarEventInput } from "@/lib/types";
import { ApiError } from "./http";

export type AgentStepStatus = "ok" | "erro" | "pendente";

export interface AgentStepDto {
  etapa: string;
  status: AgentStepStatus;
  detalhe: unknown;
}

export interface EventDto {
  id: string;
  titulo: string;
  inicio: string;
  fim: string;
  story_points?: number;
  link?: string | null;
  descricao?: string | null;
  local?: string | null;
  recurrence?: string[] | null;
  /** Goal of the AI plan this slot belongs to, if any. */
  meta?: string | null;
  /** Present (true) once the plan step was confirmed as done. */
  concluido?: boolean;
  tempo_gasto_minutos?: number;
}

export interface AgentResponseDto<TData> {
  status: "sucesso" | "erro";
  acao: string;
  periodo: { inicio: string; fim: string; duracao_minutos: number } | null;
  dados: TData | null;
  fluxo: { inicio: AgentStepDto; meio: AgentStepDto; fim: AgentStepDto };
  erro: { tipo: string; mensagem: string } | null;
}

export interface EventWriteDto {
  titulo: string;
  inicio: string;
  fim: string;
  descricao?: string;
  local?: string;
  recurrence?: string[];
}

/** Who asked for the deletion: the user in the panel, or the AI clearing a plan. */
export type DeleteOrigin = "painel_manual" | "plano_ia";

/** Payload sent to delete an event (shown to the user before a manual deletion). */
export interface DeleteEventPayload {
  acao: "excluir_evento";
  evento_id: string;
  titulo: string;
  origem: DeleteOrigin;
  confirmado: true;
  solicitado_em: string;
}

export function toCalendarEvent(dto: EventDto): CalendarEvent {
  return {
    id: dto.id,
    title: dto.titulo,
    description: dto.descricao ?? "",
    start: dto.inicio,
    end: dto.fim,
    location: dto.local ?? "",
    recurrence: dto.recurrence ?? undefined,
    link: dto.link ?? undefined,
    syncStatus: "synced",
    updatedAt: new Date().toISOString(),
    planGoal: dto.meta ?? undefined,
    completed: dto.concluido ?? false,
    spentMinutes: dto.tempo_gasto_minutos,
  };
}

export function toEventWriteDto(input: CalendarEventInput): EventWriteDto {
  return {
    titulo: input.title,
    inicio: input.start,
    fim: input.end,
    descricao: input.description,
    local: input.location,
    recurrence: input.recurrence,
  };
}

/** A calendar slot created from a plan step (the only ones that can be marked as done). */
export const isPlanTask = (event: CalendarEvent): boolean =>
  event.title.startsWith("[Destrava]") || Boolean(event.planGoal);

/** Agents never raise: failures come back as `status: "erro"`. Convert them to ApiError. */
export function unwrapAgentResponse<TData>(response: AgentResponseDto<TData>): TData {
  if (response.status === "erro" || response.dados === null) {
    throw new ApiError(
      response.erro?.mensagem ?? "O agente não conseguiu concluir a ação.",
      response.erro?.tipo ?? "AgentError",
    );
  }
  return response.dados;
}
