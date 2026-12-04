"""Held-out relevance probes: each asked as the agents ask today (keywords) and as a plain question.
They are never used to choose fixes in the self-learning loop (mekokit/learning.py)."""
from mekokit.learning import Probe

DP = "ledgerline-household"
# datapacks whose real agent searches the self-learning loop works through
LEARN_DPS = ['ledgerline-conversations', 'ledgerline-household']
PROBES = [
    Probe('How many months of expenses should our emergency fund cover?', 'emergency fund months target', DP, 'Emergency fund|months'),
    Probe('Should we get the full employer match before paying extra on debt?', 'employer match retirement', DP, 'employer match|match'),
    Probe('Which debt should extra cash go to first?', 'debt order avalanche interest', DP, 'avalanche|highest-interest'),
    Probe('How much should we save each month for a house down payment?', 'goal savings down payment monthly', DP, 'down payment|months left'),
    Probe('What should we change in our plan when a baby arrives?', 'new child baby budget childcare', DP, 'childcare|dependant'),
    Probe('Where should money we need within five years be kept?', 'goal savings cash short-term bonds', DP, 'short-term bonds|cash'),
    Probe('How much term life insurance do we need with a child?', 'term life insurance new child', DP, '10×|term life'),
    Probe('Should we pay off a loan under 5% APR early?', 'debt under 5% APR early', DP, '5% APR'),
]
