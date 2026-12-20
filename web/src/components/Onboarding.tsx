import { useState } from "react";
import { useI18n } from "../i18n";
import { Mascot } from "./Mascot";
import { Dialog } from "./ui/Dialog";

/** Three steps that explain the app, opened from the menu or with `?tour`. */
export function Onboarding({ onClose }: { onClose: () => void }) {
  const { m } = useI18n();
  const [step, setStep] = useState(0);
  const steps = m.tour.steps;
  const { title, body, state } = steps[step];
  const last = step === steps.length - 1;

  return (
    <Dialog labelledBy="tour-title" onClose={onClose}>
      <div className="grid justify-items-center gap-4 text-center">
        <Mascot state={state} size={96} />
        <div aria-live="polite" className="grid gap-3">
          <h2 id="tour-title" className="title">
            {title}
          </h2>
          <p className="note">{body}</p>
        </div>
        <p className="small" aria-hidden="true">
          {step + 1} / {steps.length}
        </p>
      </div>
      <div className="dialog-actions">
        {!last && (
          <button type="button" className="btn" onClick={onClose}>
            {m.tour.skip}
          </button>
        )}
        <button
          type="button"
          className="btn btn-primary"
          data-autofocus
          onClick={() => (last ? onClose() : setStep(step + 1))}
        >
          {last ? m.tour.start : m.tour.next}
        </button>
      </div>
    </Dialog>
  );
}
