# Nit Version Control Idea

With agentic engineering it is important now not just to consider the actual code in version control but also the provenence of the code. Why was this line written, does this apply to a requirement, any notes about this line?

Adding in comments for the entire codebase will quickly make it unmanagemeable from a token perspective
- This would map to every line in the code.

Agents often get lost in loops updating code that was purposely not touched
- before removing or making changes to the code we can see the original requirement and make a determination


Thoughts: 
- It should play nicely with git
- It should be lightweight
- It should be optimized for use by coding agents
- It should be top down and bottom up, ex: a user should be able to ask the agent what code is related to a requirement and it should be able to retrieve that code immediately
