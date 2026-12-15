/** Same bounds as the API (backend services/auth.py). */
export const MIN_PASSWORD_LENGTH = 12;

export type SetupFieldErrors = { code?: string; password?: string; confirm?: string };

export function validateSetup(code: string, password: string, confirm: string): SetupFieldErrors {
  const errors: SetupFieldErrors = {};
  if (!code.trim()) errors.code = "Enter the setup code.";
  if (password.length < MIN_PASSWORD_LENGTH) {
    errors.password = `Use at least ${MIN_PASSWORD_LENGTH} characters.`;
  }
  if (confirm !== password) errors.confirm = "The two passwords do not match.";
  return errors;
}
