import type { Metadata } from "next";
import { ChatScreen } from "@/components/chat/chat-screen";
import "driver.js/dist/driver.css";
import "./chat-tutorial.css";

export const metadata: Metadata = { title: "Chat" };

export default function ChatPage() {
  return <ChatScreen />;
}
