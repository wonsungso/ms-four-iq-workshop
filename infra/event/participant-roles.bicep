param principalId string
param searchServiceName string
param foundryAccountName string
param foundryProjectName string

resource search 'Microsoft.Search/searchServices@2023-11-01' existing = {
  name: searchServiceName
}
resource account 'Microsoft.CognitiveServices/accounts@2025-04-01-preview' existing = {
  name: foundryAccountName
}
resource project 'Microsoft.CognitiveServices/accounts/projects@2025-04-01-preview' existing = {
  parent: account
  name: foundryProjectName
}
var searchRoles = [
  '7ca78c08-252a-4471-8644-bb5ff32d4ba0'
  '1407120a-92aa-4202-b7e9-c0e197c71c8f'
  '8ebe5a00-799e-43f5-93ac-243d3dce84a7'
]
var foundryRoles = [
  '53ca6127-db72-4b80-b1b0-d745d6d5456d'
  'eadc314b-1a2d-4efa-be10-5d325db5065e'
]
resource searchAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for role in searchRoles: {
  name: guid(search.id, principalId, role)
  scope: search
  properties: {
    principalId: principalId
    principalType: 'User'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role)
  }
}]
resource accountAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for role in foundryRoles: {
  name: guid(account.id, principalId, role)
  scope: account
  properties: {
    principalId: principalId
    principalType: 'User'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role)
  }
}]
resource projectAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for role in foundryRoles: {
  name: guid(project.id, principalId, role)
  scope: project
  properties: {
    principalId: principalId
    principalType: 'User'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role)
  }
}]
