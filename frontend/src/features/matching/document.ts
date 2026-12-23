export const MAX_FILE_BYTES = 10 * 1024 * 1024;
export const MIN_TEXT = 40;
export const MAX_TEXT = 60_000;

/** Why this file cannot be sent, or "". Checked before any of it is read. */
export function fileProblem(file: File) {
  const name = file.name.toLowerCase();
  if (name.endsWith(".doc"))
    return "Older .doc files cannot be read. Save it as .docx or PDF first.";
  if (!name.endsWith(".pdf") && !name.endsWith(".docx"))
    return "Choose a PDF or a Word file (.docx).";
  if (!file.size) return "That file is empty.";
  if (file.size > MAX_FILE_BYTES) return "That file is larger than 10 MB.";
  return "";
}

/** The file's bytes as base64, for the JSON body. */
export function readBase64(file: File) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () =>
      reject(
        new Error("The browser could not read that file. Choose it again."),
      );
    reader.onload = () => {
      const url = String(reader.result); // data:<type>;base64,<data>
      resolve(url.slice(url.indexOf(",") + 1));
    };
    reader.readAsDataURL(file);
  });
}

export const fileSize = (bytes: number) =>
  bytes < 1024 * 1024
    ? `${Math.max(1, Math.round(bytes / 1024))} KB`
    : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
