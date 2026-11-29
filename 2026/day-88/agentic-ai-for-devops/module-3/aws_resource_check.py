import subprocess
from langchain_ollama import ChatOllama
from langchain_core.tools import tool
from langchain.agents import create_agent as create_react_agent

# --- AWS Resource Checker tool ---

@tool
def list_ec2_instances() -> str:
    """List all EC2 instances with their state, type, and name."""
    result = subprocess.run(
            ["aws", "ec2", "describe-instances",
             "--query", "Reservations[*].Instances[*].[InstanceId,State.Name,InstanceType]",
             "--output", "table",
             "--region", "us-west-2"],
            capture_output=True, text=True,
    )
    return result.stdout or result.stderr

llm = ChatOllama(model="llama3.2:3b", temperature=0)
tools = [list_ec2_instances]
agent = create_react_agent(llm, tools)

print("\nAWS Resource Checker Tool Agent")
print("-" * 40)
print("Check Information of AWS resources.")
print("Type 'quit' to exit.\n")

while True:
    question = input("> ").strip()
    if question.lower() in ("quit", "exit", "q"):
        break
    if not question:
        continue

    print("\nThinking...\n")
    result = agent.invoke({"messages": [("user", question)]})
    print(result["messages"][-1].content)
    print()
