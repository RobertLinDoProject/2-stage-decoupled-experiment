# Shared Frontend Presentation Index

The paper experiments share the canonical frontend/ and backend/ source at the repository root; each experiment does not carry a duplicate application. Route selection is implemented in frontend/src/main.tsx.

| Route | Page component | Purpose |
|---|---|---|
| / | frontend/src/app/App.tsx | End-to-end experiment controls and run results |
| /fault-attribution | frontend/src/app/FaultAttributionPage.tsx | Fault Attribution controls and stagewise diagnosis details |

Supporting Fault Attribution components include FaultAttributionPanel.tsx, FailureClassification.tsx, and PairedInterventionPatterns.tsx. Baseline Comparison and stagewise failure-effect analysis currently use offline runners and outputs; they do not have dedicated frontend routes. See each experiment README for reproduction guidance.

To start the frontend, use pnpm as specified by the repository-root frontend/package.json. This index does not modify or duplicate the canonical frontend source. For API startup and service dependencies, see the [official experiment guide](../../official/README.md).
