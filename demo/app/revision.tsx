import { useState } from "react";
import { labels, type Scenario } from "@/lib/scenarios";

export default function Revision({
  suggestion,
  current,
  save,
  cancel,
}: {
  suggestion: Scenario;
  current: Scenario;
  save: (plan: Scenario) => void;
  cancel: () => void;
}) {
  const [edited, setEdited] = useState(current);
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (edited.message.trim())
          save({ ...edited, message: edited.message.trim() });
      }}
    >
      <h3>Revise the proposal</h3>
      <p>
        Compare the original request with the suggested action. Your changes
        stay in this tab and still require approval.
      </p>
      <pre className="input">{suggestion.input}</pre>
      <div className="fields">
        <label>
          Input type
          <select
            value={edited.kind}
            onChange={(e) =>
              setEdited({ ...edited, kind: e.target.value as Scenario["kind"] })
            }
          >
            <option value="ticket">Support ticket</option>
            <option value="email">Customer email</option>
            <option value="log">System log</option>
          </select>
        </label>
        <label>
          Priority
          <select
            value={edited.priority}
            onChange={(e) =>
              setEdited({
                ...edited,
                priority: e.target.value as Scenario["priority"],
              })
            }
          >
            <option>P1</option>
            <option>P2</option>
            <option>P3</option>
          </select>
        </label>
        <label>
          Action
          <select
            value={edited.action}
            onChange={(e) =>
              setEdited({
                ...edited,
                action: e.target.value as Scenario["action"],
              })
            }
          >
            {Object.entries(labels).map(([k, label]) => (
              <option key={k} value={k}>
                {label}
              </option>
            ))}
          </select>
        </label>
      </div>
      <label>
        Message
        <textarea
          maxLength={500}
          value={edited.message}
          onChange={(e) => setEdited({ ...edited, message: e.target.value })}
        />
      </label>
      <div className="actions">
        <button
          className="link"
          type="button"
          onClick={() => setEdited(suggestion)}
        >
          Restore original
        </button>
        <div className="buttons">
          <button type="button" className="secondary" onClick={cancel}>
            Cancel
          </button>
          <button className="primary" disabled={!edited.message.trim()}>
            Save for review
          </button>
        </div>
      </div>
    </form>
  );
}
