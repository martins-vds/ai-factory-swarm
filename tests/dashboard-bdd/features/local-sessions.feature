Feature: Local sessions next to cloud sessions (ADR-0080, ADR-0081, ADR-0083)

  Scenario: Queued, running and delivered local sessions, beside a cloud session
    Given issue 1342 is assigned to Copilot and has WIP PR 1350 started 20 minutes ago
    And local ticket 7 "HM-07" is queued for a local worker
    And local ticket 8 "HM-08" was claimed by "wsl-vinny-1" 40 minutes ago with its lease renewed 5 minutes ago
    And local ticket 9 "HM-09" was claimed by "wsl-vinny-2" 90 minutes ago and delivered PR 30 20 minutes ago
    When I generate "sessions" and open the dashboard
    Then the active sessions table contains exactly:
      | Where               | Issue | Ticket | Elapsed      | Status  |
      | wsl-vinny-1         | #8    | HM-08  | 40 min       | running |
      | Cloud               | #1342 | LL-02  | 20 min of 60 | running |
      | Local (not claimed) | #7    | HM-07  | —            | queued  |
    And the finished sessions table contains exactly:
      | Where       | Issue | PR  | Ticket | Duration | Status    |
      | wsl-vinny-2 | #9    | #30 | HM-09  | 70 min   | delivered |
    And the summary shows "1 Running in the cloud, 1 Running locally, 1 Queued for a local worker, 0 Need a look"
    And the timeline has lanes "Cloud, wsl-vinny-1, wsl-vinny-2"

  Scenario: A local session has no 60-minute limit, but a lease that ran out needs a look
    Given local ticket 8 "HM-08" was claimed by "wsl-vinny-1" 300 minutes ago with its lease renewed 5 minutes ago
    And local ticket 10 "HM-10" was claimed by "wsl-vinny-1" 120 minutes ago and its lease ran out
    When I generate "sessions" and open the dashboard
    Then the active sessions table contains exactly:
      | Ticket | Elapsed | Status        |
      | HM-08  | 300 min | running       |
      | HM-10  | 120 min | lease expired |

  Scenario: A finished session's details: what happened, what it ran, what it cost
    Given local ticket 9 "HM-09" was claimed by "wsl-vinny-2" 90 minutes ago and delivered PR 30 20 minutes ago
    And its PR adds a session record with 3.5 credits, 1200 output tokens and these tool calls:
      | minutes | tool  | detail                   |
      | 80      | view  | src/holds/models.py      |
      | 60      | bash  | python -m pytest -q      |
      | 50      | edit  | src/holds/views.py       |
    When I generate "sessions" and open the dashboard
    And I select the timeline bar for "HM-09"
    Then the session details show "3.5 credits ($0.04) · unverified"
    And the session's events are "Claimed by a local worker, Lease taken by wsl-vinny-2, Commit abc1234: HM-09: migrate holds, PR #30 opened, Delivered"
    And the session activity table contains exactly:
      | Tool | Detail              |
      | view | src/holds/models.py |
      | bash | python -m pytest -q |
      | edit | src/holds/views.py  |
    And the canvas has no GitHub write controls or endpoints

  Scenario: A running session's details say its activity comes when it finishes
    Given local ticket 8 "HM-08" was claimed by "wsl-vinny-1" 40 minutes ago with its lease renewed 5 minutes ago
    When I generate "sessions" and open the dashboard
    And I open the details of "HM-08"
    Then the session details show "Tool activity arrives with the session's record, when it finishes."
    And the session's events start with "Claimed by a local worker, Lease taken by wsl-vinny-1, Lease renewed 1 time(s); now to"
    And the session details show "Lease until"
