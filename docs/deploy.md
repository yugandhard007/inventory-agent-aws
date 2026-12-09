# Deploying to AWS

Everything runs in one CloudFormation stack per version (`inventory-stack-v1`, `-v2`, ...). Deleting the stack removes every resource it created.

## Prerequisites

- AWS CLI v2 signed in to your account, Docker, and a region (examples use `us-east-1`).
- An OpenAI API key and a long random string for the internal `API_KEY` that the frontend uses to call the backend.

## Option 1: by hand

```bash
VERSION=v1; REGION=us-east-1
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
ECR=$ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com

# 1. Secrets, stored encrypted in SSM Parameter Store (once)
aws ssm put-parameter --name /inventory/openai-api-key --type SecureString --value "$OPENAI_API_KEY" --overwrite --region $REGION
aws ssm put-parameter --name /inventory/api-key        --type SecureString --value "$API_KEY"        --overwrite --region $REGION

# 2. Image repositories (once)
aws ecr create-repository --repository-name inventory-backend  --region $REGION
aws ecr create-repository --repository-name inventory-frontend --region $REGION

# 3. Build and push (linux/amd64 because the task definitions use X86_64)
aws ecr get-login-password --region $REGION | docker login --username AWS --password-stdin $ECR
docker build --platform linux/amd64 -f backend/Dockerfile  -t $ECR/inventory-backend:$VERSION  . && docker push $ECR/inventory-backend:$VERSION
docker build --platform linux/amd64 -f frontend/Dockerfile -t $ECR/inventory-frontend:$VERSION . && docker push $ECR/inventory-frontend:$VERSION

# 4. Network, EFS, ECS cluster and services, ALB, IAM, logs
aws cloudformation deploy --region $REGION --stack-name inventory-stack-$VERSION \
  --template-file infra/inventory-stack.yaml --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset \
  --parameter-overrides Version=$VERSION \
    BackendImage=$ECR/inventory-backend:$VERSION FrontendImage=$ECR/inventory-frontend:$VERSION

# 5. Public URL
aws cloudformation describe-stacks --region $REGION --stack-name inventory-stack-$VERSION \
  --query "Stacks[0].Outputs" --output table
```

Teardown: `aws cloudformation delete-stack --stack-name inventory-stack-$VERSION --region $REGION`.

## Option 2: GitHub Actions

```bash
# 1. Role that GitHub may assume through OIDC (once)
aws cloudformation deploy --region us-east-1 --stack-name github-oidc-inventory-agent \
  --template-file infra/github-oidc.yaml --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides GitHubRepo=<owner>/inventory-agent-aws
aws cloudformation describe-stacks --region us-east-1 --stack-name github-oidc-inventory-agent \
  --query "Stacks[0].Outputs[?OutputKey=='DeployRoleArn'].OutputValue" --output text
```

2. In the repository: Settings, Secrets and variables, Actions.
   - Variables: `AWS_ROLE_ARN` (from above), `AWS_REGION=us-east-1`, `DEPLOY_VERSION=v1`, `OPENAI_MODEL=gpt-4o-mini`
   - Secrets: `OPENAI_API_KEY`, `API_KEY`
3. Push to `main`, or run "Deploy to AWS" from the Actions tab. The run tests first, then deploys and prints the URL in the job summary.

Teardown: Actions, "Destroy AWS deployment", type `DELETE`. Then delete the `github-oidc-inventory-agent` stack.

## Measuring the deployed service

After a few chat requests:

```bash
curl -s -H "X-API-Key: $API_KEY" http://<backend-or-tunnel>/metrics
```

The backend is only reachable inside the VPC, so read `/metrics` from an ECS Exec session, or from CloudWatch Logs, where every request is logged.
For end-to-end latency from outside, time requests against the public URL.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Backend task keeps restarting | `API_KEY` or `OPENAI_API_KEY` parameter missing in SSM; check the task's stopped reason |
| `exec format error` in logs | Image built on Apple Silicon without `--platform linux/amd64` |
| Stack stuck creating the service | EFS mount targets not ready yet; wait, or check the security group for NFS (2049) |
| Chat returns `Backend error 502` | OpenAI call failed; the message includes the API error |
