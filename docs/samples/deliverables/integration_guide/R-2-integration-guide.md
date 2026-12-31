# Integration guide

## Overview
Resume exams.

## Authentication
Bearer token.

## Endpoints
- `PUT /attempts/{id}/answers/{questionId}`
- `GET /attempts/{id}/progress`

## Typical flows
Save, then resume.

## Error handling
409 when expired.
