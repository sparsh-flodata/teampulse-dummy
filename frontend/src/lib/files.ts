/** The API takes files as base64 inside JSON, at most 10 MB each. */
export const MAX_FILE_BYTES = 10 * 1024 * 1024;

export const DOCUMENT_ACCEPT = ".pdf,.docx,.txt,.md";

export type FilePayload = {
  filename: string;
  content_type: string;
  /** base64, without the "data:" prefix */
  data: string;
};

/** Why this file cannot be sent, or null. Checked before anything is read. */
export function documentProblem(file: File): string | null {
  if (!/\.(pdf|docx|txt|md)$/i.test(file.name))
    return "Choose a PDF, a Word file (.docx) or a text file.";
  if (file.size > MAX_FILE_BYTES) return "That file is larger than 10 MB.";
  if (file.size === 0) return "That file is empty.";
  return null;
}

export async function readDocument(file: File): Promise<FilePayload> {
  const problem = documentProblem(file);
  if (problem) throw new Error(problem);
  const url = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () =>
      reject(new Error("Your browser could not read that file."));
    reader.readAsDataURL(file);
  });
  return {
    filename: file.name,
    content_type: file.type,
    data: url.slice(url.indexOf(",") + 1),
  };
}
