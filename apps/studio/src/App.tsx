import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AuthProvider } from "@/auth/AuthProvider";
import { AppAvailabilityBanner } from "@/components/AppAvailabilityBanner";
import { RequireAuth } from "@/auth/RequireAuth";
import { AppShell } from "@/layout/AppShell";
import { About } from "@/pages/About";
import { Chat } from "@/pages/Chat";
import { DevComponents } from "@/pages/DevComponents";
import { Forget } from "@/pages/Forget";
import { Login } from "@/pages/Login";
import { Memory } from "@/pages/Memory";
import { TimeTravel } from "@/pages/TimeTravel";

function createQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
      },
    },
  });
}

function PlaceholderPage({
  title,
  description,
}: {
  title: string;
  description: string;
}) {
  return (
    <div className="mx-auto max-w-2xl space-y-2 py-8">
      <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
      <p className="text-sm text-muted-foreground">{description}</p>
    </div>
  );
}

export interface AppRoutesProps {
  devMode?: boolean;
  availability?: boolean;
}

export function AppRoutes({
  devMode = import.meta.env.DEV,
  availability = true,
}: AppRoutesProps) {
  return (
    <AuthProvider>
      {availability ? <AppAvailabilityBanner /> : null}
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route element={<AppShell />}>
          <Route element={<RequireAuth />}>
            {/* The start page is Chat, behind sign-in like every view but About and Login (#288). */}
            <Route index element={<Navigate to="/chat" replace />} />
            <Route path="/chat" element={<Chat />} />
            <Route path="/memory/:id?" element={<Memory />} />
            <Route path="/time" element={<TimeTravel />} />
            <Route path="/forget" element={<Forget />} />
          </Route>
          <Route path="/about" element={<About />} />
          {devMode ? (
            <Route path="/dev/components" element={<DevComponents />} />
          ) : null}
          <Route
            path="*"
            element={
              <PlaceholderPage
                title="Page not found"
                description="The requested route is not available."
              />
            }
          />
        </Route>
      </Routes>
    </AuthProvider>
  );
}

export interface AppProps {
  devMode?: boolean;
}

export function App({ devMode = import.meta.env.DEV }: AppProps) {
  const [queryClient] = useState(createQueryClient);

  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AppRoutes devMode={devMode} availability />
      </BrowserRouter>
    </QueryClientProvider>
  );
}
