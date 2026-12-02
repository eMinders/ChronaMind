import { request } from "./client";

export interface AppAvailability {
  status: "up";
}

export function getAppAvailability(
  signal?: AbortSignal,
): Promise<AppAvailability> {
  return request<AppAvailability>("/health", { auth: "none", signal });
}
