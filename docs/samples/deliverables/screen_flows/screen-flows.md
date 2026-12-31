# Screen flows — R-2: Resume exam after disconnection

## S-1 · Autosave answers
As learner, I want each answer saved as I go.

```mermaid
flowchart TD
  S_1_0["Learner selects an answer"]
  S_1_1["Save indicator shows 'Saving…' then 'Saved'"]
  S_1_0 --> S_1_1
  S_1_offline>"offline: Banner says answers will sync when back online"]
  S_1_1 -.-> S_1_offline
```

| Screen | Purpose | Key elements |
|---|---|---|
| Question screen | Answer one question | Answer options, Save status |

| State | Behaviour |
|---|---|
| offline | Banner says answers will sync when back online |
| success | Inline 'Saved' status next to the question number |

| Element | Text |
|---|---|
| Offline banner | You're offline. Your answers will be saved when you reconnect. |

**Accessibility**
- Save status changes are announced with aria-live=polite

## S-2 · Resume from last question
As learner, I want to continue my exam attempt from the last answered question.

```mermaid
flowchart TD
  S_2_0["Learner opens the exam"]
  S_2_1["Resume dialog shows progress"]
  S_2_2["Learner continues"]
  S_2_0 --> S_2_1
  S_2_1 --> S_2_2
  S_2_error>"error: Message explains the attempt can no longer be resumed"]
  S_2_2 -.-> S_2_error
```

| Screen | Purpose | Key elements |
|---|---|---|
| Resume dialog | Confirm resuming | Progress, Time left, Continue button |

| State | Behaviour |
|---|---|
| loading | Skeleton of the question screen while progress loads |
| error | Message explains the attempt can no longer be resumed |

| Element | Text |
|---|---|
| Continue button | Continue exam |

**Accessibility**
- Dialog traps focus and returns it to the first unanswered question
