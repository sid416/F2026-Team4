// The banner shown when a plan could not be made. When sending the same request again may
// work (the server was asleep, busy or failed), it offers a "Try again" button so the
// traveler does not have to click through the form a second time.

interface Props {
  message: string;
  // Shown under the message when a previous plan is still on screen.
  planStillShown: boolean;
  // Set when retrying may help; the button calls it.
  onRetry?: () => void;
}

export function PlanError({ message, planStillShown, onRetry }: Props) {
  return (
    <div className="panel error-panel" role="alert">
      <p className="error-message">
        {message}
        {planStillShown && " Your current plan is still below."}
      </p>
      {onRetry && (
        <button type="button" className="button-secondary error-retry" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  );
}
