Feature: Fresh data under the viewer's own identity

  Scenario: Generate with the runner's credentials
    Given the runner is signed in to the GitHub CLI
    When I generate "needs" and "sessions"
    Then the GitHub reads used the runner's credentials
    When the runner cannot read "ai-factory-synthetic-target"
    Then "needs" and "sessions" generation fail with that repository's gh error

  Scenario: Every table shows when it was generated
    Given all datasets were generated 4 minutes ago
    When I open the dashboard
    Then every dataset shows its Generated time and no stale datasets
    When all datasets were generated 6 minutes ago
    And I wait for the next poll
    Then only "sessions" is stale
    When all datasets were generated 61 minutes ago
    And I wait for the next poll
    Then only "needs, sessions" is stale

  Scenario: The data can be checked and rerun
    When I generate "needs" and open the dashboard
    And I open the "needs" generator details
    Then the details show the generator source and the command that actually ran

  Scenario: Manually refresh both datasets
    When I open the dashboard
    And I choose manual refresh
    And I refresh the dashboard
    Then a refresh of both datasets is requested

  Scenario: Set an automatic refresh interval or switch it off
    When I open the dashboard
    And I set refresh to every 1 minute
    Then both datasets refresh after 1 minute
    When I choose manual refresh
    Then no automatic refresh occurs for 2 minutes

  Scenario: Manual refresh runs both generators even before the default cadence expires
    When I open the dashboard with fixture generators
    And I choose manual refresh
    And I click Refresh now
    Then both generators run again

  Scenario: Invalid intervals do not start automatic refresh
    When I open the dashboard
    And I set refresh to every 0 minute
    Then the interval is reported as invalid
    And no automatic refresh occurs for 2 minutes

  Scenario: The dashboard takes no actions
    Given "ai-factory-swarm" has an open ready PR 202
    And issue 1342 is assigned to Copilot and has WIP PR 1350 started 52 minutes ago
    When I generate "needs" and "sessions" and open the dashboard
    Then the canvas has no GitHub write controls or endpoints
