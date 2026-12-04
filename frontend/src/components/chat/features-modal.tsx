"use client";

import { CalendarCheck2, CalendarPlus, Eye, ListChecks, type LucideIcon, PencilLine, SlidersHorizontal } from "lucide-react";
import { Modal } from "@/components/ui/modal";

interface Feature {
  icon: LucideIcon;
  title: string;
  description: string;
  /** What to type in the chat; omitted for features outside the chat. */
  example?: string;
}

/** Everything the Destrava does, in the order a new user meets it. */
const FEATURES: Feature[] = [
  {
    icon: ListChecks,
    title: "Planejar projetos",
    description:
      "Descreva o projeto (onde ele roda, as funcionalidades e as tecnologias) e o prazo: eu divido em etapas, estimo o esforço com story points e encaixo nos seus horários livres. Antes de agendar, você marca no cartão de quais etapas cada uma depende, e eu só crio os eventos depois que você confirma o plano e clica em Agendar.",
    example:
      "Quero criar um app de receitas para celular em React Native, com backend em Node.js e banco PostgreSQL: cadastro e login, busca de receitas por ingrediente, favoritos e lista de compras. Prazo de 3 semanas.",
  },
  {
    icon: Eye,
    title: "Visualizar a agenda",
    description:
      "Pergunte pelos seus horários livres, pelos eventos de um dia ou por conflitos. Antes de consultar, eu mostro o período que entendi para você conferir ou ajustar.",
    example: "Quais horários livres eu tenho amanhã?",
  },
  {
    icon: CalendarPlus,
    title: "Agendar compromissos",
    description:
      "Peça para marcar um evento no Google Agenda, com o dia e os horários de início e fim. Eu mostro o dia e o horário num cartão, você ajusta se precisar e confirma.",
    example: "Marque estudar cálculo amanhã das 14h às 16h",
  },
  {
    icon: PencilLine,
    title: "Editar e excluir eventos",
    description:
      "Mude o horário ou o nome de um evento, ou apague um, também pelo chat. Primeiro você confirma no cartão qual evento eu vou procurar (dia e hora); depois, na edição, você confere o novo dia e horário no cartão; na exclusão, confere o evento antes de apagar.",
    example: "Mude a reunião de sexta para das 16h às 17h",
  },
  {
    icon: CalendarCheck2,
    title: "Painel Agenda",
    description:
      "No botão Agenda (o ícone de calendário no topo) você vê, cria, edita e exclui eventos sem usar o chat. Ao concluir uma etapa de projeto, informe quanto tempo levou: isso deixa as próximas estimativas mais precisas.",
  },
  {
    icon: SlidersHorizontal,
    title: "Suas preferências",
    description:
      "Neste menu você ajusta o horário de sono (nunca marco nada enquanto você dorme), o tempo mínimo de uma hora livre e a calibração dos story points, ou restaura os padrões.",
  },
];

export function FeaturesModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <Modal
      open={open}
      onClose={onClose}
      size="lg"
      title="O que o Destrava faz"
      description="Tudo pelo chat, em português do dia a dia. Alguns exemplos do que você pode escrever:"
    >
      <ul className="space-y-4">
        {FEATURES.map(({ icon: Icon, title, description, example }) => (
          <li key={title} className="flex gap-3">
            <span className="grid size-9 shrink-0 place-items-center rounded-xl bg-violet-600/20 text-violet-300">
              <Icon className="size-4" aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <p className="text-sm font-medium text-white">{title}</p>
              <p className="mt-0.5 text-sm text-slate-300">{description}</p>
              {example && <p className="mt-1 text-sm text-violet-200/90 italic">“{example}”</p>}
            </div>
          </li>
        ))}
      </ul>
    </Modal>
  );
}
