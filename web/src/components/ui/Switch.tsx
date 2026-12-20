/** A real checkbox with role="switch": the whole row is the target. */
export function Switch({
  label,
  caption,
  checked,
  disabled,
  onChange,
}: {
  label: string;
  caption?: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="switch">
      <span className="switch-text">
        <span>{label}</span>
        {caption && <span className="small">{caption}</span>}
      </span>
      <input
        type="checkbox"
        role="switch"
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span className="switch-track" aria-hidden="true" />
    </label>
  );
}
