<!-- Source: https://docs.github.com/en/rest/about-the-rest-api/breaking-changes
     Retrieved: 2026-12-03. Short excerpt of the one change that affects this endpoint. -->

# Breaking changes in API version 2026-03-10 that affect `GET /repos/{owner}/{repo}/issues`

## Remove deprecated singular "assignee" field from Issue and Pull Request endpoints

The singular `assignee` field is removed from issue and pull request responses.
Read assignees from the `assignees` array instead. `GET /repos/{owner}/{repo}/issues`
is one of the affected endpoints.

Requests that do not send the `X-GitHub-Api-Version` header use version `2022-11-28`,
which still returns the singular `assignee` field.
