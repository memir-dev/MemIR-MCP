// UTF-8 Vietnamese & CRLF test fixture
export const ERROR_LABEL = "Không còn lỗi vặt lặp lại nữa";

export function formatVietnameseNote(msg: string): string {
  return `${ERROR_LABEL}: ${msg}`;
}
