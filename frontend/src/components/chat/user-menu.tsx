"use client";

import { AnimatePresence, motion } from "framer-motion";
import { CalendarCheck2, CalendarOff, CircleHelp, Clock, Gauge, LogOut, Moon, RotateCcw, Sparkles } from "lucide-react";
import { useRouter } from "next/navigation";
import { type ReactNode, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { FeaturesModal } from "./features-modal";
import { useDismiss } from "@/hooks/use-dismiss";
import { getInitials } from "@/lib/format";
import type { User } from "@/lib/types";
import { useAuthStore } from "@/store/auth-store";
import { useCalendarStore } from "@/store/calendar-store";
import { ApiError } from "@/services/http";
import { profileRestored } from "@/services/onboarding";
import { profileService } from "@/services/profile-service";
import { selectAwaitingAnswer, useChatStore } from "@/store/chat-store";
import { toast } from "@/store/toast-store";
import { useUiStore } from "@/store/ui-store";

/** Each option starts the matching question in the chat (services/onboarding.ts). */
const ADJUSTMENTS = [
  { label: "Ajustar horário de sono", command: "configurar sono", icon: Moon },
  { label: "Ajustar hora livre", command: "configurar hora livre", icon: Clock },
  { label: "Horários fixos", command: "configurar horários fixos", icon: CalendarOff },
  { label: "Recalibrar story points", command: "calibrar", icon: Gauge },
] as const;

function MenuItem({
  icon,
  disabled,
  onClick,
  children,
}: {
  icon: ReactNode;
  disabled?: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      role="menuitem"
      disabled={disabled}
      onClick={onClick}
      className="flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-sm text-slate-200 transition hover:bg-white/8 hover:text-white disabled:pointer-events-none disabled:opacity-45"
    >
      {icon}
      {children}
    </button>
  );
}

export function Avatar({ user, size = "size-9" }: { user: User; size?: string }) {
  if (user.avatarUrl) {
    return (
      // eslint-disable-next-line @next/next/no-img-element -- remote Google avatar, no optimization needed
      <img
        src={user.avatarUrl}
        alt=""
        referrerPolicy="no-referrer"
        className={`${size} shrink-0 rounded-full object-cover ring-1 ring-purple-400/40`}
      />
    );
  }
  return (
    <span
      aria-hidden="true"
      className={`${size} grid shrink-0 place-items-center rounded-full bg-gradient-to-br from-violet-400 to-violet-700 text-xs font-semibold ring-1 ring-purple-300/40`}
    >
      {getInitials(user.name)}
    </span>
  );
}

export function UserMenu({
  user,
  onShowTutorial,
}: {
  user: User;
  onShowTutorial: () => void;
}) {
  const router = useRouter();
  const signOut = useAuthStore((state) => state.signOut);
  const [open, setOpen] = useState(false);
  const [confirmRestore, setConfirmRestore] = useState(false);
  const [showFeatures, setShowFeatures] = useState(false);
  const [restoring, setRestoring] = useState(false);
  // The options type into the chat: wait while a reply streams or a Sim/Não question is open.
  const chatBusy = useChatStore((state) => state.isGenerating || selectAwaitingAnswer(state));
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);

  useDismiss(rootRef, open, () => setOpen(false));

  async function handleSignOut() {
    setOpen(false);
    useChatStore.getState().resetConversation();
    useUiStore.getState().closePanel();
    useCalendarStore.getState().reset();
    await signOut();
    router.replace("/");
  }

  function adjust(command: string) {
    setOpen(false);
    void useChatStore.getState().sendMessage(command);
  }

  async function handleRestore() {
    setRestoring(true);
    try {
      await profileService.restoreDefaults(user.email);
      profileRestored();
      setConfirmRestore(false);
      toast.success("Padrões restaurados: sono das 22h às 6h, hora livre de 30 min e 60 min por story point.");
    } catch (error) {
      toast.error(error instanceof ApiError ? error.message : "Não foi possível restaurar os padrões. Tente novamente.");
    } finally {
      setRestoring(false);
    }
  }

  return (
    <div ref={rootRef} className="relative">
      <button
        ref={buttonRef}
        type="button"
        data-tutorial="settings"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Conta de ${user.name}`}
        onClick={() => setOpen((value) => !value)}
        className="flex items-center gap-2.5 rounded-full p-0.5 transition hover:bg-white/5 lg:pr-3"
      >
        <Avatar user={user} />
        <span className="hidden min-w-0 text-left lg:block">
          <span className="block max-w-40 truncate text-sm leading-tight font-medium">
            {user.name}
          </span>
          <span className="block max-w-40 truncate text-xs leading-tight text-muted">
            {user.email}
          </span>
        </span>
      </button>

      <AnimatePresence>
        {open && (
          <motion.div
            role="menu"
            aria-label="Conta"
            initial={{ opacity: 0, y: -6, scale: 0.98 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -4, scale: 0.98 }}
            transition={{ duration: 0.16 }}
            className="glass glow absolute right-0 z-50 mt-2 max-h-[calc(100dvh-5rem)] w-72 origin-top-right overflow-y-auto rounded-2xl p-1.5"
          >
            <div className="flex items-center gap-3 px-3 py-3">
              <Avatar user={user} size="size-10" />
              <div className="min-w-0">
                <p className="truncate text-sm font-medium">{user.name}</p>
                <p className="truncate text-xs text-muted">{user.email}</p>
              </div>
            </div>
            <p className="mx-1.5 mb-1.5 flex items-center gap-2 rounded-xl bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
              <CalendarCheck2 className="size-3.5 shrink-0" aria-hidden="true" />
              Google Agenda conectado (leitura e escrita)
            </p>
            <MenuItem
              icon={<Sparkles className="size-4 text-violet-300" aria-hidden="true" />}
              onClick={() => {
                setOpen(false);
                setShowFeatures(true);
              }}
            >
              Funcionalidades
            </MenuItem>
            <MenuItem
              icon={<CircleHelp className="size-4 text-violet-300" aria-hidden="true" />}
              onClick={() => {
                setOpen(false);
                buttonRef.current?.focus();
                onShowTutorial();
              }}
            >
              Rever tutorial
            </MenuItem>
            <p className="px-3 pt-1.5 pb-1 text-[0.68rem] font-medium tracking-wide text-muted uppercase">
              Preferências
            </p>
            {ADJUSTMENTS.map(({ label, command, icon: Icon }) => (
              <MenuItem
                key={command}
                icon={<Icon className="size-4 text-muted" aria-hidden="true" />}
                disabled={chatBusy}
                onClick={() => adjust(command)}
              >
                {label}
              </MenuItem>
            ))}
            <MenuItem
              icon={<RotateCcw className="size-4 text-muted" aria-hidden="true" />}
              onClick={() => {
                setOpen(false);
                setConfirmRestore(true);
              }}
            >
              Restaurar padrões
            </MenuItem>
            <div className="mx-3 my-1.5 h-px bg-purple-500/15" aria-hidden="true" />
            <MenuItem icon={<LogOut className="size-4 text-muted" aria-hidden="true" />} onClick={handleSignOut}>
              Sair da conta
            </MenuItem>
          </motion.div>
        )}
      </AnimatePresence>

      <FeaturesModal open={showFeatures} onClose={() => setShowFeatures(false)} />

      <Modal
        open={confirmRestore}
        onClose={() => setConfirmRestore(false)}
        title="Restaurar padrões?"
        description="Suas preferências voltam aos valores de fábrica. Eventos já marcados na agenda não mudam."
        busy={restoring}
        footer={
          <>
            <Button variant="secondary" disabled={restoring} onClick={() => setConfirmRestore(false)}>
              Cancelar
            </Button>
            <Button icon={<RotateCcw className="size-4" aria-hidden="true" />} loading={restoring} onClick={handleRestore}>
              Restaurar
            </Button>
          </>
        }
      >
        <ul className="space-y-1.5 text-sm text-slate-300">
          <li>• Sono: dormir às 22h e acordar às 6h</li>
          <li>• Hora livre: brechas de pelo menos 30 min</li>
          <li>• Story point: 60 min de trabalho (desfaz a calibração)</li>
        </ul>
      </Modal>
    </div>
  );
}
