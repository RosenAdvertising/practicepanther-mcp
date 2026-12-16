# Changelog

## 0.2.0 (unreleased)

- Added four MCP safety hints to each of the 36 tools. The server exposes 23 reads, 13 writes and no deletes.
- Added capability, workflow and safety resources. The existing security notes address serves the same safety reference.
- Updated docket reviews to check both open task statuses and distinguish overdue work from tasks due at midnight.
- Added structured page information alongside the existing list results. The firm users resource still returns up to 100 users.
- Added error codes and retry guidance. Update objects and new primary contacts now reject a top-level `id` field.
- Documented installation for four MCP clients and added offline checks for workflow examples and registry metadata.

## 0.1.0

- Initial support for PracticePanther API v2, including OAuth setup, account and matter management, tasks, calendar and billing.
