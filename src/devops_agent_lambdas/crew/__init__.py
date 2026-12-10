"""Crew room: hosted web app to recruit, equip and talk to AWS DevOps Agents.

Each agent the operator recruits becomes its own Agent Space. The app keeps
the board (imported repositories, agents, chat lines) in DynamoDB and applies
every confirmed change straight to the AWS DevOps Agent API.
"""
