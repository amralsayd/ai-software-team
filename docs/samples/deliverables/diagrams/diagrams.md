# Diagrams — R-2: Resume exam after disconnection

Mermaid diagrams generated from the approved analysis. They render on GitHub, GitLab, and in most Markdown viewers; the `.mmd` files open in mermaid.live or draw.io.

## Backlog map

```mermaid
flowchart LR
  R_2["R-2: Resume exam after disconnection"]
  F_1["F-1: Resume interrupted exam"]
  R_2 --> F_1
  S_1(["S-1: Autosave answers"])
  F_1 --> S_1
  T_1[/"T-1 backend"/]
  S_1 --> T_1
  T_2[/"T-2 frontend"/]
  S_1 --> T_2
  T_3[/"T-3 testing"/]
  S_1 --> T_3
  S_2(["S-2: Resume from last question"])
  F_1 --> S_2
  T_4[/"T-4 backend"/]
  S_2 --> T_4
  T_5[/"T-5 frontend"/]
  S_2 --> T_5
  T_6[/"T-6 testing"/]
  S_2 --> T_6
```

## Task dependencies (arrow = must finish first)

```mermaid
flowchart LR
  T_1["T-1 Answer autosave API (3 pts)"]:::backend
  T_2["T-2 Save status indicator (3 pts)"]:::frontend
  T_3["T-3 Autosave tests (2 pts)"]:::testing
  T_4["T-4 Progress API (3 pts)"]:::backend
  T_5["T-5 Resume dialog (5 pts)"]:::frontend
  T_6["T-6 Resume tests (2 pts)"]:::testing
  T_1 --> T_2
  T_1 --> T_3
  T_2 --> T_3
  T_4 --> T_5
  T_5 --> T_6
  classDef backend fill:#dbeafe,stroke:#1d4ed8
  classDef frontend fill:#dcfce7,stroke:#15803d
  classDef ux fill:#fae8ff,stroke:#a21caf
  classDef testing fill:#fef3c7,stroke:#b45309
  classDef devops fill:#e5e7eb,stroke:#374151
```

## Components

```mermaid
flowchart TB
  subgraph backend["Backend"]
    C_Attempt_service["Attempt service: Stores answers and attempt state"]
  end
  subgraph frontend["Frontend"]
    C_Exam_player["Exam player: Renders questions and save status"]
  end
  API{{"API: 2 endpoints"}}
  API --> C_Attempt_service
  C_Exam_player --> API
```

## Data model

```mermaid
erDiagram
  ExamAttempt {
    string id
    string learner_id
    string status
    string last_question_id
    string time_left
  }
```

## Concept map

```mermaid
flowchart LR
  K_Exam_attempt(("Exam attempt"))
  K_Exam_attempt --- R_2["R-2"]
  K_Exam_attempt --- S_2["S-2"]
  K_Exam_attempt --- T_4["T-4"]
  K_Exam_timer(("Exam timer"))
  K_Exam_timer --- R_2["R-2"]
  K_Learner(("Learner"))
  K_Learner --- R_2["R-2"]
  K_Learner --- S_1["S-1"]
  K_Learner --- S_2["S-2"]
```
