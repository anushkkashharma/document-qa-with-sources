# Incident Response Procedure

Version 2.3 · Effective 15 May 2026 · Owner: IT Security

## Purpose

This procedure describes how security incidents are reported, classified and handled. A security incident is any event that threatens the confidentiality, integrity or availability of company information or systems.

## Reporting an incident

Anyone who suspects a security incident must report it straight away to the Security Operations team through the incident hotline or the #security-incidents channel.
Do not try to investigate the incident yourself, and do not delete any emails, files or logs that may be evidence.
Suspicious emails should be reported with the "Report phishing" button in the mail client.

## Severity levels

| Severity | Example | Response time | Who leads |
|----------|---------|---------------|-----------|
| SEV-1 Critical | Ransomware, confirmed breach of customer data | 15 minutes, 24/7 | Head of IT Security |
| SEV-2 High | Compromised staff account, malware on one laptop | 1 hour, 24/7 | Security Operations lead |
| SEV-3 Medium | Phishing email clicked but no credentials entered | 4 business hours | On-call security analyst |
| SEV-4 Low | Policy breach with no data exposed | 2 business days | Security analyst |

## Handling steps

1. Contain the incident, for example by isolating the affected laptop from the network or disabling the account.
2. Preserve evidence: take copies of relevant logs before making changes.
3. Eradicate the cause and recover systems from known-good backups.
4. Notify affected parties. If personal information may have been exposed, Legal & Compliance must be told within 24 hours so it can assess whether regulators and individuals have to be notified.
5. Close the incident only after the incident lead has confirmed that systems are back to normal.

## After the incident

A post-incident review must be held within 10 business days for every SEV-1 and SEV-2 incident.
The review is blameless and its actions are tracked until they are complete.
