Feature: Cost of finished sessions (ADR-0082, ADR-0083)

  Scenario: Credits are unverified until the target's billing check matches them
    Given local ticket 9 "HM-09" was claimed by "wsl-vinny-2" 90 minutes ago and delivered PR 30 20 minutes ago
    And its PR adds a session record with 3.5 credits, 1200 output tokens and these tool calls:
      | minutes | tool | detail |
      | 60      | bash | pytest |
    When I generate "sessions" and open the dashboard
    Then the finished sessions table contains exactly:
      | Ticket | Cost                                  |
      | HM-09  | 3.5 credits ($0.04) unverified        |
    And the cost table contains exactly:
      | Sessions | Verified credits | Unverified credits | Without credits | Output tokens | USD (all credits) |
      | 1        | 0                | 3.5                | 0               | 1,200         | $0.04             |

  Scenario: A verified day, grouped by agent
    Given local ticket 9 "HM-09" was claimed by "wsl-vinny-2" 90 minutes ago and delivered PR 30 20 minutes ago
    And its PR adds a session record with 3.5 credits, 1200 output tokens and these tool calls:
      | minutes | tool | detail |
      | 60      | bash | pytest |
    And the target's billing check verified today's credits
    When I generate "sessions" and open the dashboard
    And I group costs by "agent"
    Then the cost table contains exactly:
      | Agent        | Sessions | Verified credits | Unverified credits | Without credits |
      | afs-migrator | 1        | 3.5              | 0                  | 0               |

  Scenario: A finished session without a record is counted, not priced
    Given issue 1342 is assigned to Copilot and has WIP PR 1350 started 52 minutes ago
    When PR 1350 dropped "[WIP]" 5 minutes ago
    And I generate "sessions" and open the dashboard
    And I group costs by "where"
    Then the cost table contains exactly:
      | Where | Sessions | Verified credits | Unverified credits | Without credits |
      | Cloud | 1        | 0                | 0                  | 1               |
