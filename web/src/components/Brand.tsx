import { Mascot } from "./Mascot";

export function Brand() {
  return (
    <div className="brand">
      <span className="mascot-tile" aria-hidden="true">
        <Mascot size={38} />
      </span>
      <p className="brand-name">
        <span className="wordmark" lang="hi">
          इको साथी
        </span>
        <span className="wordmark-latin" lang="en">
          EchoSaathi
        </span>
      </p>
    </div>
  );
}
