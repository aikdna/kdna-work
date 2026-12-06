import type { GroupedQuestion } from "./types";

export function groupedAnswers(questions: readonly GroupedQuestion[], raw: string) {
  try {
    const answers: unknown = JSON.parse(raw);
    if (!answers || typeof answers !== "object" || Array.isArray(answers)) return undefined;
    return questions.map(({ header, question }) => {
      const key = header || question;
      const value = Object.prototype.hasOwnProperty.call(answers, key)
        ? (answers as Record<string, unknown>)[key] : undefined;
      return { question: key, answer: typeof value === "string" ? value : undefined };
    });
  } catch {
    return undefined;
  }
}
