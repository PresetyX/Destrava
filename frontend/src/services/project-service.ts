/**
 * Project planner on the backend (backend/main.py and backend/chat.py).
 *
 *   POST /projetos            -> Planejador (Ollama + RAG) + story points of the neural network.
 *                                The deadline comes from `prazo` or is read from the text itself
 *                                by the Supervisor ("até amanhã", "tenho uma semana", "20/12").
 *   POST /prazos/interpretar  -> reads a deadline from a short answer ("até sexta").
 *   POST /projetos/agendar    -> deadline class + calendar preview (nothing created yet).
 *   POST /projetos/agendar/confirmar -> creates the previewed events.
 *   POST /projetos/etapas/replanejar -> a new version of one step, from the user's comment.
 */
import { type DeadlineClass, type ModelId, type ProjectPlan, type ProjectTask, taskDependencies } from "@/lib/types";
import type { EventDto } from "./contracts";
import { ApiError, request } from "./http";

export interface ProjectTaskDto {
  etapa: number;
  titulo: string;
  objetivo: string;
  entregaveis: string;
  demonstracao: string;
  /** Steps that must be done first ([] = none). The scheduler places the steps in free order. */
  dependencias?: number[];
  /** Older backends: a single step (0 = none). */
  dependencia?: number;
  story_points: number;
  /** story_points x the user's minutes per story point (calibration, POST /calibracao). */
  tempo_estimado_minutos?: number;
}

export interface ProjectPlanDto {
  /** YYYY-MM-DD, or null when neither `prazo` nor the text had a deadline. */
  prazo: string | null;
  tarefas: ProjectTaskDto[];
  /** The plan is ready but the user still has to say the deadline. */
  precisa_prazo?: boolean;
  /** The planner could not make sense of the project; `mensagem` asks for details. */
  nao_entendi?: boolean;
  mensagem?: string;
}

/** Kind of the ApiError thrown when the planner asks for more details. */
export const NOT_UNDERSTOOD = "NotUnderstood";

export function toProjectTask(dto: ProjectTaskDto): ProjectTask {
  const dependsOn = Array.isArray(dto.dependencias)
    ? [...dto.dependencias].sort((a, b) => a - b)
    : dto.dependencia
      ? [dto.dependencia]
      : [];
  return {
    step: dto.etapa,
    title: dto.titulo,
    goal: dto.objetivo,
    deliverables: dto.entregaveis,
    demo: dto.demonstracao,
    dependsOn,
    suggestedDependsOn: dependsOn,
    storyPoints: dto.story_points,
    estimatedMinutes: dto.tempo_estimado_minutos,
  };
}

export function toTaskDto(task: ProjectTask): ProjectTaskDto {
  return {
    etapa: task.step,
    titulo: task.title,
    objetivo: task.goal,
    entregaveis: task.deliverables,
    demonstracao: task.demo,
    dependencias: taskDependencies(task),
    story_points: task.storyPoints,
    ...(task.estimatedMinutes ? { tempo_estimado_minutos: task.estimatedMinutes } : {}),
  };
}

export interface PlannedProject {
  plan: ProjectPlan;
  /** True when the backend found no deadline: `plan.deadline` is empty until the user gives one. */
  needsDeadline: boolean;
}

export const projectService = {
  /** `deadline` (YYYY-MM-DD) is optional: without it the backend reads it from the text. */
  async planProject(
    description: string,
    deadline: string | null,
    modelId: ModelId,
    signal?: AbortSignal,
  ): Promise<PlannedProject> {
    const dto = await request<ProjectPlanDto>("/projetos", {
      method: "POST",
      body: JSON.stringify({
        texto: description,
        modelo: modelId,
        ...(deadline ? { prazo: deadline } : {}),
      }),
      signal,
    });

    if (dto?.nao_entendi) {
      throw new ApiError(dto.mensagem ?? "Não entendi. Pode descrever o projeto com mais detalhes?", NOT_UNDERSTOOD);
    }
    if (!Array.isArray(dto?.tarefas) || dto.tarefas.length === 0) {
      throw new ApiError("O planejador não devolveu nenhuma etapa. Tente descrever o projeto com mais detalhes.", "EmptyPlan");
    }
    return {
      plan: {
        description,
        deadline: dto.prazo ?? deadline ?? "",
        tasks: dto.tarefas.map(toProjectTask).sort((a, b) => a.step - b.step),
      },
      needsDeadline: !dto.prazo && !deadline,
    };
  },

  /**
   * Asks the planner for a new version of one step, saying what was not good about it.
   * The backend keeps the step number and its dependencies and estimates the story points again;
   * the caller swaps the step in the plan.
   */
  async replanStep(
    plan: ProjectPlan,
    step: number,
    feedback: string,
    modelId: ModelId,
    signal?: AbortSignal,
  ): Promise<ProjectTask> {
    const dto = await request<{ tarefa: ProjectTaskDto }>("/projetos/etapas/replanejar", {
      method: "POST",
      body: JSON.stringify({
        texto: plan.description,
        prazo: plan.deadline,
        tarefas: plan.tasks.map(toTaskDto),
        etapa: step,
        feedback,
        modelo: modelId,
      }),
      signal,
    });
    if (!dto?.tarefa || dto.tarefa.etapa !== step) {
      throw new ApiError("O planejador não devolveu a nova versão da etapa. Tente de novo.", "EmptyStep");
    }
    return toProjectTask(dto.tarefa);
  },

  /** Deadline (YYYY-MM-DD) in a short answer, or null. Rejects with the backend message if it already passed. */
  async interpretDeadline(text: string, signal?: AbortSignal): Promise<string | null> {
    const dto = await request<{ prazo: string | null }>("/prazos/interpretar", {
      method: "POST",
      body: JSON.stringify({ texto: text }),
      signal,
    });
    return dto.prazo;
  },
};

export type { DeadlineClass } from "@/lib/types";

export interface ScheduleSlotDto {
  titulo: string;
  inicio: string;
  fim: string;
  descricao?: string;
  story_points?: number;
}

/** One busy all-day date (POST /projetos/agendar, status "autorizacao_dia_inteiro"). */
export interface BusyDayDto {
  data: string;
  dia_semana: string;
  eventos: string[];
}

export interface SchedulePreviewDto {
  status: "confirmacao" | "erro" | "esclarecimento" | "autorizacao_dia_inteiro";
  mensagem: string;
  classificacao?: DeadlineClass;
  /** The released days changed the deadline class: the user must review the preview. */
  prazo_alterado?: boolean;
  classificacao_original?: DeadlineClass;
  dados?: {
    classificacao?: DeadlineClass;
    eventos?: ScheduleSlotDto[];
    classificacao_original?: DeadlineClass;
    classificacao_alternativa?: DeadlineClass;
    dias?: BusyDayDto[];
    dias_ocupados?: ScheduleSlotDto[];
    /** Dates (YYYY-MM-DD) the user released for the steps. */
    dias_liberados?: string[];
  };
}

export interface ScheduleResultDto {
  status: "sucesso" | "parcial" | "erro" | "cancelado";
  mensagem: string;
  dados?: { eventos_criados?: EventDto[] };
}

/** Deadline class releasing only some busy days (POST /projetos/agendar/simular-dia-inteiro). */
export interface AllDaySimulationDto {
  status: "sucesso" | "erro";
  mensagem?: string;
  classificacao?: DeadlineClass;
  prazo_alterado?: boolean;
}

export const scheduleService = {
  preview(plan: ProjectPlan, signal?: AbortSignal): Promise<SchedulePreviewDto> {
    return request<SchedulePreviewDto>("/projetos/agendar", {
      method: "POST",
      body: JSON.stringify({
        prazo: plan.deadline,
        tarefas: plan.tasks.map(toTaskDto),
      }),
      signal,
    });
  },
  /** Releases the chosen busy all-day dates (YYYY-MM-DD) for the steps; [] keeps them all free. */
  authorizeAllDay(days: string[], signal?: AbortSignal): Promise<SchedulePreviewDto> {
    return request<SchedulePreviewDto>("/projetos/agendar/autorizar-dia-inteiro", {
      method: "POST",
      body: JSON.stringify({ confirmado: days.length > 0, dias: days }),
      signal,
    });
  },
  /** Deadline class with only `days` released; the busy-day question stays open. */
  simulateAllDay(days: string[], signal?: AbortSignal): Promise<AllDaySimulationDto> {
    return request<AllDaySimulationDto>("/projetos/agendar/simular-dia-inteiro", {
      method: "POST",
      body: JSON.stringify({ dias: days }),
      signal,
    });
  },
  confirm(confirmed: boolean, signal?: AbortSignal): Promise<ScheduleResultDto> {
    return request<ScheduleResultDto>("/projetos/agendar/confirmar", {
      method: "POST",
      body: JSON.stringify({ confirmado: confirmed }),
      signal,
    });
  },
};
