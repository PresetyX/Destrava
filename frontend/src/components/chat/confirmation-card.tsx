"use client";

import { motion } from "framer-motion";
import {
  CalendarCheck2,
  CalendarClock,
  CalendarDays,
  CalendarPlus,
  CalendarSearch,
  CalendarX2,
  Info,
  Search,
  Trash2,
  TriangleAlert,
} from "lucide-react";
import { type FormEvent, type ReactNode, useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { formatLongDate } from "@/lib/format";
import type {
  ChatMessage,
  ConfirmationValues,
  RecurrenceConfirmationConfig,
} from "@/lib/types";
import { todayIso } from "@/services/project-planner";

type Card = NonNullable<ChatMessage["confirmationForm"]>;

/**
 * Wall-clock date and time of an ISO string in the project time zone, as the backend sent it:
 * "2026-12-03T14:00:00-03:00" -> ["2026-12-03", "14:00"]. No conversion to the browser zone.
 */
const split = (iso: string): [string, string] => [iso.slice(0, 10), iso.slice(11, 16)];
const brDate = (date: string) => date.split("-").reverse().join("/");
const longDate = (date: string) => formatLongDate(`${date}T12:00:00`);
const addDays = (date: string, days: number) => {
  const d = new Date(`${date}T12:00:00`);
  d.setDate(d.getDate() + days);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};
const nowLocal = () => {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${todayIso()}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
};

/**
 * "03/12/2026, 14:00–16:00", "03/12/2026, o dia todo" or "03/12/2026 a 05/12/2026".
 * An end at midnight counts as the end of the day before.
 */
function when(inicio: string, fim: string): string {
  const [d1, t1] = split(inicio);
  let [d2, t2] = split(fim);
  if (t2 === "00:00" && d2 > d1) [d2, t2] = [addDays(d2, -1), "23:59"];
  const wholeDays = t1 === "00:00" && t2 === "23:59";
  if (d1 === d2) return wholeDays ? `${brDate(d1)}, o dia todo` : `${brDate(d1)}, ${t1}–${t2}`;
  return wholeDays ? `${brDate(d1)} a ${brDate(d2)}` : `${brDate(d1)} ${t1} até ${brDate(d2)} ${t2}`;
}

const TITLES = {
  visualizar: { title: "Consultar agenda", confirm: "Consultar", icon: CalendarSearch },
  criar: { title: "Novo evento", confirm: "Agendar", icon: CalendarPlus },
  editar: { title: "Editar evento", confirm: "Salvar edição", icon: CalendarClock },
  excluir: { title: "Excluir evento", confirm: "Excluir evento", icon: Trash2 },
  buscar: { title: "Procurar evento", confirm: "Procurar", icon: Search },
} as const;

type PeriodCard = Exclude<Card, { acao: "buscar" }>;
type SearchCardData = Extract<Card, { acao: "buscar" }>;

/** What the query will check (not a result yet): the card must not read as "the day is free". */
const QUERY_TITLES = {
  livres: "Consultar horários livres",
  eventos: "Consultar compromissos",
  conflitos: "Consultar conflitos",
} as const;
const QUERY_GOALS = {
  livres: "quais horários estão livres",
  eventos: "quais compromissos estão marcados",
  conflitos: "se há eventos em conflito",
} as const;

/** "no dia 03/12/2026, entre 00:00 e 23:59": the period of a query, never "o dia todo". */
function queryPeriod(inicio: string, fim: string): string {
  const [d1, t1] = split(inicio);
  let [d2, t2] = split(fim);
  if (t2 === "00:00" && d2 > d1) [d2, t2] = [addDays(d2, -1), "23:59"];
  return d1 === d2
    ? `no dia ${brDate(d1)}, entre ${t1} e ${t2}`
    : `entre ${brDate(d1)} às ${t1} e ${brDate(d2)} às ${t2}`;
}
const CHANGE_LABELS = { titulo: "Novo título", descricao: "Descrição", local: "Local" } as const;
const RECURRENCE_SCOPES = {
  ocorrencia: "Somente esta ocorrência",
  todas: "Todas as ocorrências da série",
  esta_e_seguintes: "Esta ocorrência e as seguintes",
} as const;
const WEEKDAYS = [
  { code: "MO", label: "Seg" },
  { code: "TU", label: "Ter" },
  { code: "WE", label: "Qua" },
  { code: "TH", label: "Qui" },
  { code: "FR", label: "Sex" },
  { code: "SA", label: "Sáb" },
  { code: "SU", label: "Dom" },
] as const;

/** The new start and end, when the card edits them (an edit of only title or place has none). */
function timeOf(card: PeriodCard): { inicio: string; fim: string } | null {
  if (card.acao === "excluir" || !card.inicio || !card.fim) return null;
  return { inicio: card.inicio, fim: card.fim };
}

/** Initial field values. A query that ends at midnight shows the day before, until 23:59. */
function initialFields(card: PeriodCard) {
  if (card.acao === "excluir" || !card.inicio || !card.fim) return null;
  const [startDate, startTime] = split(card.inicio);
  let [endDate, endTime] = split(card.fim);
  if (card.acao === "visualizar" && endTime === "00:00" && endDate > startDate) {
    endDate = addDays(endDate, -1);
    endTime = "23:59";
  }
  if ((card.acao === "criar" || card.acao === "editar") && card.recurrence_config) {
    endDate = card.recurrence_config.until ?? "";
  }
  return { startDate, startTime, endDate, endTime };
}

function recurrenceSummary(
  config: RecurrenceConfirmationConfig,
  weekdays: string[],
  until: string,
  startTime: string,
  endTime: string,
  startDate: string,
): string {
  const interval = config.interval;
  const frequency =
    config.frequency === "DAILY"
      ? interval === 1 ? "Todos os dias" : `A cada ${interval} dias`
      : config.frequency === "WEEKLY"
        ? `${interval === 1 ? "Toda" : `A cada ${interval} semanas,`} ${WEEKDAYS
            .filter((day) => weekdays.includes(day.code))
            .map((day) => day.label.toLowerCase())
            .join(" e ")}`
        : interval === 1
          ? `Todo dia ${Number(startDate.slice(8, 10))}`
          : `A cada ${interval} meses, dia ${Number(startDate.slice(8, 10))}`;
  const untilText = until ? `, até ${brDate(until)}` : ", sem data final";
  return `${frequency}, ${startTime}–${endTime}${untilText}`;
}

const inputClass =
  "w-full rounded-xl border border-purple-500/30 bg-ink-950 px-3 py-2 text-sm text-white [color-scheme:dark] focus:border-violet-400 focus:outline-none aria-[invalid=true]:border-rose-400/70";

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="flex min-w-0 flex-1 flex-col gap-1 text-xs text-slate-400">
      {label}
      {children}
    </label>
  );
}

/** Record left on a card once answered: "Confirmado: ..." or "Cancelado". */
function AnsweredCard({ confirmed, summary }: { confirmed: boolean; summary: string }) {
  return (
    <p
      className={`mt-4 flex w-fit items-center gap-2 rounded-xl border px-3.5 py-2 text-sm ${
        confirmed
          ? "border-emerald-400/25 bg-emerald-500/10 text-emerald-100"
          : "border-white/10 bg-white/5 text-slate-400"
      }`}
    >
      {confirmed ? (
        <CalendarCheck2 className="size-4 shrink-0" aria-hidden="true" />
      ) : (
        <CalendarX2 className="size-4 shrink-0" aria-hidden="true" />
      )}
      {confirmed ? `Confirmado: ${summary}` : "Cancelado"}
    </p>
  );
}

function InactiveCard() {
  return (
    <p className="mt-4 flex w-fit items-center gap-2 rounded-xl border border-white/10 bg-white/5 px-3.5 py-2 text-sm text-slate-400">
      <CalendarDays className="size-4 shrink-0" aria-hidden="true" />
      Não confirmado
    </p>
  );
}

type CardProps<C> = {
  card: C & { answer?: Card["answer"] };
  /** False when a reply streams or this is not the latest message. */
  active: boolean;
  onAnswer: (confirmed: boolean, values?: ConfirmationValues) => void;
};

/**
 * Confirmation card of the Supervisor, shown before it views, creates, edits or deletes.
 * Editing and deleting start with the search card (which event, on which day and time); then the
 * card of the operation itself.
 */
export function ConfirmationCard(props: CardProps<Card>) {
  const { card } = props;
  return card.acao === "buscar" ? (
    <SearchCard {...props} card={card} />
  ) : (
    <PeriodConfirmationCard {...props} card={card} />
  );
}

/**
 * "Vou procurar o evento X no dia Y às H": the day and time of the event to edit or delete,
 * editable. An empty time searches the whole day.
 */
function SearchCard({ card, active, onAnswer }: CardProps<SearchCardData>) {
  const [day, setDay] = useState(card.data);
  const [hour, setHour] = useState(card.hora ?? "");
  const hintId = useId();

  if (card.answer) {
    const values = card.answer.values as { data: string; hora: string } | undefined;
    const [d, h] = values ? [values.data, values.hora] : [card.data, card.hora ?? ""];
    return (
      <AnsweredCard
        confirmed={card.answer.confirmed}
        summary={`procurar ${card.titulo} em ${brDate(d)}${h ? `, com início às ${h}` : ", em qualquer horário"}`}
      />
    );
  }
  if (!active) return <InactiveCard />;

  const changed = day !== card.data || hour !== (card.hora ?? "");
  function submit(event: FormEvent) {
    event.preventDefault();
    if (!day) return;
    onAnswer(true, changed ? { data: day, hora: hour } : undefined);
  }

  return (
    <motion.form
      onSubmit={submit}
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ type: "spring", stiffness: 320, damping: 28 }}
      aria-label="Procurar evento"
      aria-describedby={hintId}
      className="mt-4 w-full max-w-md rounded-2xl border border-purple-500/25 bg-ink-900/80 p-4"
    >
      <p className="flex items-center gap-2 text-sm font-medium text-white">
        <Search className="size-4 text-violet-300" aria-hidden="true" />
        Procurar evento para {card.operacao === "editar" ? "editar" : "excluir"}
      </p>
      <p className="mt-2 text-sm font-medium text-white">{card.titulo}</p>
      <p id={hintId} className={`mt-3 flex items-start gap-1.5 text-xs ${card.aviso ? "text-amber-200" : "text-violet-200"}`}>
        <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
        <span>
          {card.aviso ?? (
            <>
              Vou procurar esse evento no dia <strong className="text-white">{brDate(card.data)}</strong>
              {card.hora ? (
                <>
                  , com início às <strong className="text-white">{card.hora}</strong>
                </>
              ) : (
                ", em qualquer horário"
              )}
              . Ainda não procurei: ajuste se precisar e clique em <strong className="text-white">Procurar</strong>.
            </>
          )}
        </span>
      </p>
      <div className="mt-3 flex gap-2">
        <Field label="Dia">
          <input type="date" required value={day} onChange={(e) => setDay(e.target.value)} className={inputClass} />
        </Field>
        <Field label="Hora de início (opcional)">
          <input type="time" value={hour} onChange={(e) => setHour(e.target.value)} className={inputClass} />
        </Field>
      </div>
      <p className="mt-1.5 text-xs text-slate-500">Sem hora, procuro em qualquer horário do dia.</p>
      {!day && <p className="mt-1.5 text-xs text-rose-300">Escolha o dia do evento.</p>}
      <div className="mt-3 flex gap-2">
        <Button variant="secondary" onClick={() => onAnswer(false)} className="flex-1">
          Cancelar
        </Button>
        <Button type="submit" disabled={!day} className="flex-1">
          Procurar
        </Button>
      </div>
    </motion.form>
  );
}

/**
 * Card of the operation, shown instead of Sim and Não before it views, creates, edits or deletes. It shows what was understood ("Detectamos ..., confira") in editable date and
 * time fields; deleting shows only the event. While it waits, the chat is blocked: the user clicks
 * Confirmar (with the values, when changed) or Cancelar.
 */
function PeriodConfirmationCard({ card, active, onAnswer }: CardProps<PeriodCard>) {
  const initial = initialFields(card);
  const [fields, setFields] = useState(initial);
  const recurrenceConfig =
    card.acao === "criar" || card.acao === "editar" ? card.recurrence_config : undefined;
  const [weekdays, setWeekdays] = useState<RecurrenceConfirmationConfig["weekdays"]>(
    recurrenceConfig?.weekdays ?? [],
  );
  const hintId = useId();
  const meta = TITLES[card.acao];
  const Icon = meta.icon;

  if (card.answer) {
    const { confirmed, values } = card.answer;
    const period = values && "inicio" in values ? values : null;
    const shown = period ?? timeOf(card) ?? (card.acao === "excluir" || card.acao === "editar" ? card.evento : null)!;
    const confirmedRecurrence = period?.recurrence_config ?? recurrenceConfig;
    const confirmedWeekdays = period?.recurrence_config?.weekdays ?? weekdays;
    const confirmedUntil = period?.recurrence_config
      ? period.recurrence_config.until ?? ""
      : fields?.endDate ?? "";
    const summary =
      card.acao === "visualizar"
        ? `consultar ${queryPeriod(shown.inicio, shown.fim)}`
        : `${when(shown.inicio, shown.fim)}${
            confirmedRecurrence
              ? ` · ${recurrenceSummary(
                  confirmedRecurrence,
                  confirmedWeekdays,
                  confirmedUntil,
                  split(shown.inicio)[1],
                  split(shown.fim)[1],
                  split(shown.inicio)[0],
                )}`
              : ""
          }`;
    return <AnsweredCard confirmed={confirmed} summary={summary} />;
  }

  if (!active) return <InactiveCard />;

  const start = fields ? `${fields.startDate}T${fields.startTime}` : "";
  // The single-day cards (create, edit) end on the start date; the query has its own end date.
  const endDate = fields ? (card.acao === "visualizar" ? fields.endDate : fields.startDate) : "";
  // A query until 23:59 goes until midnight, so the last minute of the day is included.
  const end = !fields
    ? ""
    : card.acao === "visualizar" && fields.endTime === "23:59"
      ? `${addDays(endDate, 1)}T00:00`
      : `${endDate}T${fields.endTime}`;
  const incomplete =
    fields !== null &&
    (!fields.startDate ||
      !fields.startTime ||
      !fields.endTime ||
      (card.acao === "visualizar" && !fields.endDate));
  const inverted = fields !== null && !incomplete && end <= start;
  const past = fields !== null && !incomplete && card.acao !== "visualizar" && start <= nowLocal();
  const startWeekday =
    fields?.startDate && recurrenceConfig?.frequency === "WEEKLY"
      ? (["SU", "MO", "TU", "WE", "TH", "FR", "SA"][
          new Date(`${fields.startDate}T12:00:00`).getDay()
        ] as RecurrenceConfirmationConfig["weekdays"][number])
      : undefined;
  const recurrenceError =
    recurrenceConfig?.frequency === "WEEKLY" && weekdays.length === 0
      ? "Selecione ao menos um dia da semana."
      : startWeekday && !weekdays.includes(startWeekday)
        ? "A data de início precisa coincidir com um dia da semana selecionado."
      : recurrenceConfig && fields?.endDate && fields.endDate < fields.startDate
        ? "A data final da recorrência deve ser igual ou posterior à data de início."
        : null;
  const error = incomplete
    ? "Preencha a data de início e os horários."
    : inverted
      ? "O fim deve ser depois do início."
      : past
        ? "Esse horário já passou. Escolha um a partir de agora."
        : recurrenceError;
  const fieldsChanged =
    fields !== null &&
    initial !== null &&
    ((Object.keys(fields) as (keyof typeof fields)[]).some((key) =>
      key === "endDate" && card.acao !== "visualizar" && !recurrenceConfig
        ? false
        : fields[key] !== initial[key],
    ) ||
      (recurrenceConfig !== undefined &&
        weekdays.join(",") !== recurrenceConfig.weekdays.join(",")));
  const changed = Boolean(fieldsChanged);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (error) return;
    const recurrenceValues =
      recurrenceConfig && fields
        ? {
            ...recurrenceConfig,
            weekdays,
            until: fields.endDate || null,
          }
        : undefined;
    onAnswer(
      true,
      changed
        ? {
            inicio: start,
            fim: end,
            ...(recurrenceValues ? { recurrence_config: recurrenceValues } : {}),
          }
        : undefined,
    );
  }

  const set = (key: keyof NonNullable<typeof fields>) => (event: { target: { value: string } }) =>
    setFields((current) => (current ? { ...current, [key]: event.target.value } : current));
  const toggleWeekday = (day: RecurrenceConfirmationConfig["weekdays"][number]) =>
    setWeekdays((current) =>
      current.includes(day)
        ? current.filter((value) => value !== day)
        : WEEKDAYS.filter((value) => [...current, day].includes(value.code)).map((value) => value.code),
    );
  const minDate = card.acao === "visualizar" ? undefined : todayIso();

  const time = timeOf(card);
  const detected = time ? when(time.inicio, time.fim) : null;
  const overlaps = card.acao === "criar" || card.acao === "editar" ? (card.sobreposicoes ?? []) : [];
  const recurrenceText =
    recurrenceConfig && fields
      ? recurrenceSummary(
          recurrenceConfig,
          weekdays,
          fields.endDate,
          fields.startTime,
          fields.endTime,
          fields.startDate,
        )
      : card.acao === "criar" || card.acao === "editar"
        ? card.resumo_recurrence
        : undefined;

  return (
    <motion.form
      onSubmit={submit}
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ type: "spring", stiffness: 320, damping: 28 }}
      aria-label={meta.title}
      aria-describedby={hintId}
      className="mt-4 w-full max-w-md rounded-2xl border border-purple-500/25 bg-ink-900/80 p-4"
    >
      <p className="flex items-center gap-2 text-sm font-medium text-white">
        <Icon className={`size-4 ${card.acao === "excluir" ? "text-rose-300" : "text-violet-300"}`} aria-hidden="true" />
        {card.acao === "visualizar" ? QUERY_TITLES[card.tipo] : meta.title}
      </p>

      {/* What the card is about: the query type, the new event's title, the event being changed. */}
      <div className="mt-2 space-y-1 text-sm text-slate-300">
        {card.acao === "visualizar" && (
          <p>
            Vou verificar <span className="font-medium text-white">{QUERY_GOALS[card.tipo]}</span> na sua agenda
            no período abaixo.
          </p>
        )}
        {card.acao === "criar" && (
          <>
            <p className="font-medium text-white">{card.titulo}</p>
            {recurrenceText && (
              <p className="text-slate-400">
                Recorrência: <span className="text-slate-200">{recurrenceText}</span>
              </p>
            )}
          </>
        )}
        {(card.acao === "editar" || card.acao === "excluir") && (
          <p>
            <span className="font-medium text-white">{card.evento.titulo}</span>
            <span className="text-slate-400"> · {longDate(split(card.evento.inicio)[0])}, {split(card.evento.inicio)[1]}–{split(card.evento.fim)[1]}</span>
          </p>
        )}
        {card.acao === "editar" &&
          Object.entries(card.alteracoes ?? {}).map(([key, value]) => (
            <p key={key} className="text-slate-400">
              {CHANGE_LABELS[key as keyof typeof CHANGE_LABELS]}: <span className="text-slate-200">{value || "(vazio)"}</span>
            </p>
          ))}
        {card.acao === "editar" && recurrenceText && (
          <p className="text-slate-400">
            Alteração da recorrência: <span className="text-slate-200">{recurrenceText}</span>
          </p>
        )}
        {card.acao === "editar" && card.escopo_edicao && (
          <p className="text-slate-400">
            Escopo: <span className="text-slate-200">{RECURRENCE_SCOPES[card.escopo_edicao]}</span>
          </p>
        )}
        {card.acao === "excluir" && card.escopo_exclusao && (
          <p className="text-slate-400">
            Escopo: <span className="text-slate-200">{RECURRENCE_SCOPES[card.escopo_exclusao]}</span>
          </p>
        )}
      </div>

      <p
        id={hintId}
        className={`mt-3 flex items-start gap-1.5 text-xs ${card.aviso ? "text-amber-200" : "text-violet-200"}`}
      >
        <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
        <span>
          {card.aviso ? (
            <>{card.aviso} Escolha outro dia ou horário.</>
          ) : card.acao === "excluir" ? (
            <>Esse evento será removido do seu Google Agenda.</>
          ) : !detected ? (
            <>O dia e o horário do evento continuam os mesmos.</>
          ) : card.acao === "visualizar" ? (
            <>
              Período da busca: <strong className="text-white">{queryPeriod(card.inicio, card.fim)}</strong>. Ainda
              não consultei: o resultado aparece depois que você clicar em{" "}
              <strong className="text-white">Consultar</strong>.
            </>
          ) : (
            <>
              Detectamos <strong className="text-white">{detected}</strong>, confira.
            </>
          )}
        </span>
      </p>

      {fields && card.acao === "visualizar" && (
        <div className="mt-3 space-y-2">
          <div className="flex gap-2">
            <Field label="Buscar de (dia)">
              <input type="date" required value={fields.startDate} onChange={set("startDate")} className={inputClass} />
            </Field>
            <Field label="Hora">
              <input type="time" required value={fields.startTime} onChange={set("startTime")} className={inputClass} />
            </Field>
          </div>
          <div className="flex gap-2">
            <Field label="Até (dia)">
              <input type="date" required value={fields.endDate} onChange={set("endDate")} aria-invalid={inverted || undefined} className={inputClass} />
            </Field>
            <Field label="Hora">
              <input type="time" required value={fields.endTime} onChange={set("endTime")} aria-invalid={inverted || undefined} className={inputClass} />
            </Field>
          </div>
        </div>
      )}

      {/* An edit of only the title, description or place has no date fields. */}
      {fields && recurrenceConfig && (card.acao === "criar" || card.acao === "editar") && (
        <div className="mt-3 space-y-2">
          <div className="flex gap-2">
            <Field label="Data de início">
              <input
                type="date"
                required
                min={minDate}
                value={fields.startDate}
                onChange={set("startDate")}
                aria-invalid={past || undefined}
                className={inputClass}
              />
            </Field>
            <Field label="Repetir até (opcional)">
              <input
                type="date"
                min={fields.startDate || minDate}
                value={fields.endDate}
                onChange={set("endDate")}
                aria-invalid={Boolean(fields.endDate && fields.endDate < fields.startDate) || undefined}
                className={inputClass}
              />
            </Field>
          </div>
          <div className="flex gap-2">
            <Field label="Hora de início">
              <input type="time" required value={fields.startTime} onChange={set("startTime")} aria-invalid={past || inverted || undefined} className={inputClass} />
            </Field>
            <Field label="Hora de fim">
              <input type="time" required value={fields.endTime} onChange={set("endTime")} aria-invalid={inverted || undefined} className={inputClass} />
            </Field>
          </div>
          {recurrenceConfig.frequency === "WEEKLY" && (
            <div>
              <p className="mb-1.5 text-xs text-slate-400">Dias da semana</p>
              <div role="group" aria-label="Dias da semana da recorrência" className="grid grid-cols-7 gap-1.5">
                {WEEKDAYS.map((day) => {
                  const selected = weekdays.includes(day.code);
                  return (
                    <button
                      key={day.code}
                      type="button"
                      aria-pressed={selected}
                      onClick={() => toggleWeekday(day.code)}
                      className={`rounded-lg border px-1 py-2 text-xs transition ${
                        selected
                          ? "border-violet-400/70 bg-violet-600/25 text-white"
                          : "border-white/10 bg-white/5 text-slate-300 hover:border-violet-400/50 hover:bg-white/10"
                      }`}
                    >
                      {day.label}
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      )}

      {fields && !recurrenceConfig && (card.acao === "criar" || card.acao === "editar") && (
        <div className="mt-3 space-y-2">
          <Field label={card.acao === "editar" ? "Novo dia" : "Dia"}>
            <input type="date" required min={minDate} value={fields.startDate} onChange={set("startDate")} aria-invalid={past || undefined} className={inputClass} />
          </Field>
          <div className="flex gap-2">
            <Field label="Início">
              <input type="time" required value={fields.startTime} onChange={set("startTime")} aria-invalid={past || inverted || undefined} className={inputClass} />
            </Field>
            <Field label="Fim">
              <input type="time" required value={fields.endTime} onChange={set("endTime")} aria-invalid={inverted || undefined} className={inputClass} />
            </Field>
          </div>
        </div>
      )}

      {error && <p className="mt-1.5 text-xs text-rose-300">{error}</p>}

      {/* The time already has events: a warning, not a block. Gone once the time is changed
          (the server checks the new time and warns again if needed). */}
      {overlaps.length > 0 && !changed && (
        <div role="note" className="mt-3 rounded-xl border border-amber-400/30 bg-amber-500/10 px-3 py-2.5 text-xs text-amber-100">
          <p className="flex items-center gap-1.5 font-medium">
            <TriangleAlert className="size-3.5 shrink-0" aria-hidden="true" />
            Esse horário se sobrepõe a{" "}
            {overlaps.every((event) => event.fixo)
              ? overlaps.length === 1
                ? "um horário fixo seu"
                : `${overlaps.length} horários fixos seus`
              : overlaps.length === 1
                ? "outro evento"
                : `${overlaps.length} compromissos`}
            :
          </p>
          <ul className="mt-1.5 space-y-0.5 pl-5">
            {overlaps.map((event) => (
              <li key={`${event.titulo}-${event.inicio}`} className="list-disc">
                <span className="font-medium">{event.titulo}</span> · {when(event.inicio, event.fim)}
                {event.fixo && <> · horário fixo seu, que não está no Google Agenda</>}
              </li>
            ))}
          </ul>
          <p className="mt-1.5 text-amber-200/80">
            Você pode {card.acao === "criar" ? "agendar" : "salvar"} mesmo assim ou escolher outro horário.
          </p>
        </div>
      )}

      <div className="mt-3 flex gap-2">
        <Button variant="secondary" onClick={() => onAnswer(false)} className="flex-1">
          Cancelar
        </Button>
        <Button
          type="submit"
          variant={card.acao === "excluir" ? "danger" : "primary"}
          disabled={Boolean(error)}
          className="flex-1"
        >
          {meta.confirm}
        </Button>
      </div>
    </motion.form>
  );
}
