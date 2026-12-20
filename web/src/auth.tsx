import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { ApiError, api, setSignedOutHandler, type User } from "./api";

export type AuthState =
  | { status: "loading" }
  | { status: "unreachable" }
  /** The server runs without accounts, for one person on one machine. */
  | { status: "local" }
  | { status: "signedOut"; registrationOpen: boolean; expired: boolean }
  | { status: "signedIn"; user: User };

type Auth = {
  state: AuthState;
  retry: () => void;
  signedIn: (user: User) => void;
  signedOut: () => void;
};

const AuthContext = createContext<Auth | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "loading" });
  const [registrationOpen, setRegistrationOpen] = useState(false);
  const [attempt, setAttempt] = useState(0);

  // biome-ignore lint/correctness/useExhaustiveDependencies: `attempt` re-runs this on retry
  useEffect(() => {
    let current = true;
    const load = async (): Promise<AuthState> => {
      const config = await api.config();
      if (!config.auth_required) return { status: "local" };
      if (current) setRegistrationOpen(config.registration_open);
      try {
        return { status: "signedIn", user: await api.resume() };
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 401) throw error;
        return {
          status: "signedOut",
          registrationOpen: config.registration_open,
          expired: false,
        };
      }
    };
    setState({ status: "loading" });
    load()
      .catch((): AuthState => ({ status: "unreachable" }))
      .then((next) => {
        if (current) setState(next);
      });
    return () => {
      current = false;
    };
  }, [attempt]);

  useEffect(() => {
    setSignedOutHandler(() =>
      setState({ status: "signedOut", registrationOpen, expired: true }),
    );
  }, [registrationOpen]);

  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  const signedIn = useCallback((user: User) => setState({ status: "signedIn", user }), []);
  const signedOut = useCallback(
    () => setState({ status: "signedOut", registrationOpen, expired: false }),
    [registrationOpen],
  );
  const value = useMemo(
    () => ({ state, retry, signedIn, signedOut }),
    [state, retry, signedIn, signedOut],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): Auth {
  const value = useContext(AuthContext);
  if (value === null) throw new Error("useAuth must be used inside AuthProvider");
  return value;
}
