"use client";

import { useI18n } from "@/lib/i18nClient";
import { inRunOrder, scenarioPreview } from "@/lib/validationScenarios";

type PreviewQuestion = { question: string; conversation_key?: string | null; turn?: number | null };
const SHOWN = 3;

/** What a chosen CSV will ask, before it is uploaded: the scenario count and the first questions in the order they run (both chat test pages). */
export function ValidationUploadPreview({ questions }: { questions: PreviewQuestion[] }) {
  const { t, format } = useI18n();
  if (!questions.length) return null;
  const { singles, scenarios } = scenarioPreview(questions);
  return <>
    {scenarios.length ? <p className="batch-scenario-preview">{format("validationScenarioPreview", { singles, scenarios: scenarios.length, turns: scenarios.reduce((sum, item) => sum + item.turns, 0) })}</p> : null}
    <ol className="batch-question-preview">
      {inRunOrder(questions).slice(0, SHOWN).map((item, index) => <li key={`${item.question}-${index}`}>{item.conversation_key ? `${format("validationScenarioTurnLabel", { key: item.conversation_key, turn: item.turn ?? 0 })}${t("labelColon")}` : ""}{item.question}</li>)}
      {questions.length > SHOWN ? <li>{format("projectChatMoreQuestions", { count: questions.length - SHOWN })}</li> : null}
    </ol>
  </>;
}
