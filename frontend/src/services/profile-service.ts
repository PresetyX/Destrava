/**
 * User profile on the backend (backend/perfil.py and the calibration routes in backend/main.py).
 *
 *   GET  /perfil?email=      -> sleep hours and calibration of the account (null when missing).
 *   PUT  /perfil/sono        -> saves the hours to sleep and wake up.
 *   PUT  /perfil/hora-livre  -> saves the shortest calendar gap that counts as free time.
 *   PUT  /perfil/horarios-fixos -> saves the fixed busy times besides sleep (empty list = none).
 *   POST /perfil/restaurar   -> back to the defaults (sleep 22h-6h, free time 30 min, 60 min per story point).
 *   POST /perfil/interpretar -> reads "11 da noite", "7h30" or "1h30" from a free-text answer.
 *   GET  /calibracao         -> sample tasks with known story points.
 *   POST /calibracao         -> minutes the user would take for each one (null = skipped).
 */
import type { FixedBlock } from "@/lib/types";
import { request } from "./http";

export interface SleepDto {
  /** HH:MM */
  dormir: string;
  /** HH:MM */
  acordar: string;
}

export interface ProfileDto {
  email: string;
  sono: SleepDto | null;
  calibracao: { minutos_por_story_point: number } | null;
  minutos_por_story_point: number;
  /** False until the user answers the "hora livre" question (the backend then uses 30). */
  min_free_slot_configurado: boolean;
  /** Shortest gap, in minutes, that counts as free time for scheduling (30 by default). */
  min_free_slot_minutes: number;
  /** False until the user answers the fixed-times question (even with "Não tenho"). */
  horarios_fixos_configurado: boolean;
  /** Fixed busy times besides sleep, not on Google Calendar. */
  horarios_fixos: FixedBlock[];
}

/** Accepted range for the "hora livre", same as the backend (PUT /perfil/hora-livre). */
export const MIN_FREE_SLOT_RANGE = { min: 10, max: 240 } as const;

export interface CalibrationQuestionDto {
  titulo: string;
  objetivo: string;
  entregaveis: string;
  demonstracao: string;
}

/** duracao: calibration; minutos: free time. Both ask the unit of "10" and of "2:20". */
type InterpretKind = "dormir" | "acordar" | "duracao" | "minutos";

/** POST /perfil/interpretar. When the answer is ambiguous, valor is null and the chat asks. */
export interface InterpretDto {
  valor: string | number | null;
  /** Sleep hour that may be morning or night ("10" -> ["10:00", "22:00"]). */
  opcoes?: string[];
  /** Duration without a unit ("10"): minutes, hours or days? */
  sem_unidade?: number;
  /** Duration written as a clock ("2:20" -> [2, 20]): 2h20 or 2 min e 20 s? */
  relogio?: [number, number];
}

const json = (body: unknown): RequestInit => ({ body: JSON.stringify(body) });

export const profileService = {
  get(email: string, signal?: AbortSignal): Promise<ProfileDto> {
    return request<ProfileDto>(`/perfil?email=${encodeURIComponent(email)}`, { signal });
  },

  saveSleep(email: string, sleep: SleepDto, signal?: AbortSignal): Promise<ProfileDto> {
    return request<ProfileDto>("/perfil/sono", { method: "PUT", signal, ...json({ email, ...sleep }) });
  },

  saveFreeSlot(email: string, minutes: number, signal?: AbortSignal): Promise<ProfileDto> {
    return request<ProfileDto>("/perfil/hora-livre", {
      method: "PUT",
      signal,
      ...json({ email, min_free_slot_minutes: minutes }),
    });
  },

  saveFixedBlocks(email: string, blocks: FixedBlock[], signal?: AbortSignal): Promise<ProfileDto> {
    return request<ProfileDto>("/perfil/horarios-fixos", {
      method: "PUT",
      signal,
      ...json({ email, horarios: blocks }),
    });
  },

  /** Saves the factory values; the account stays configured (no first-run questions again). */
  restoreDefaults(email: string, signal?: AbortSignal): Promise<ProfileDto> {
    return request<ProfileDto>("/perfil/restaurar", { method: "POST", signal, ...json({ email }) });
  },

  /** "HH:MM" for dormir/acordar, minutes for duracao/minutos; null when not understood or ambiguous. */
  async interpret(text: string, kind: InterpretKind, signal?: AbortSignal): Promise<string | number | null> {
    return (await this.interpretDetailed(text, kind, signal)).valor;
  },

  /** Same as interpret, plus what to ask when the answer is ambiguous. */
  interpretDetailed(text: string, kind: InterpretKind, signal?: AbortSignal): Promise<InterpretDto> {
    return request<InterpretDto>("/perfil/interpretar", {
      method: "POST",
      signal,
      ...json({ texto: text, tipo: kind }),
    });
  },

  async calibrationQuestions(signal?: AbortSignal): Promise<CalibrationQuestionDto[]> {
    const { perguntas } = await request<{ perguntas: CalibrationQuestionDto[] }>("/calibracao", { signal });
    return perguntas;
  },

  async saveCalibration(answers: (number | null)[], signal?: AbortSignal): Promise<void> {
    await request<{ status: string }>("/calibracao", { method: "POST", signal, ...json(answers) });
  },
};
