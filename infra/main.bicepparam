using './main.bicep'

param prefix = 'docqa'
param imageTag = 'latest'
param authUsername = 'admin'
// Pass secrets at deploy time, never commit them:
//   az deployment group create ... -p authPassword=$AUTH_PASSWORD sessionSecret=$(openssl rand -hex 32)
param authPassword = readEnvironmentVariable('DOCQA_AUTH_PASSWORD', '')
param sessionSecret = readEnvironmentVariable('DOCQA_SESSION_SECRET', '')
param llmBaseUrl = ''
