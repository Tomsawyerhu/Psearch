from neo4j import GraphDatabase


def METHOD_QUERY(full_qualified_name, simple_name):
    """
    Find the method node
    :param full_qualified_name: fully qualified method name
    :param simple_name: method name
    :return:
    """
    return (
        "MATCH (n:Method)\n"
        f"WHERE n.full_qualified_name = '{full_qualified_name}'\n"
        f"and n.name = '{simple_name}'\n"
        f"RETURN n"
    )


def ClAZZ_QUERY(full_qualified_name):
    """
    Find the class node
    :param full_qualified_name: fully qualified class name (can be a list or a string)
    :return:
    """
    assert isinstance(full_qualified_name,str) or isinstance(full_qualified_name,list)
    search_area = full_qualified_name
    if isinstance(full_qualified_name,str):
        search_area=f"'{search_area}'"
    return (
        "MATCH (n:Clazz)\n"
        f"WHERE n.full_qualified_name {'IN' if isinstance(full_qualified_name,list) else '='} {search_area}\n"
        f"RETURN n"
    )


def METHOD_LIST_QUERY(full_qualified_name):
    """
    Find the methods defined in the class
    :param full_qualified_name: fully qualified class name
    :return:
    """
    return (
        "MATCH (a:Clazz)-[r:CONTAIN]-(n:Method)\n"
        f"WHERE a.full_qualified_name = '{full_qualified_name}'\n"
        "RETURN n"
    )

def FIELD_LIST_QUERY(full_qualified_name):
    """
    Find the class fields defined in the class
    :param full_qualified_name: fully qualified class name
    :return:
    """
    return (
        "MATCH (a:Clazz)-[r:CONTAIN]-(n:Field)\n"
        f"WHERE a.full_qualified_name = '{full_qualified_name}'\n"
        "RETURN n"
    )


def IMPORT_QUERY(full_qualified_name):
    """
    Find the imports of the class
    :param full_qualified_name: fully qualified class name
    :return:
    """
    return (
        "MATCH (a:Clazz)-[r:IMPORT]->(n:Clazz)\n"
        f"WHERE a.full_qualified_name = '{full_qualified_name}'\n"
        "RETURN n"
    )


def METHOD2METHOD_INVOKE_QUERY(signature):
    """
    Find called functions (excluding self-calls)
    :param signature: signature of the function node
    :return:
    """
    return (
        "MATCH (a:Method)-[r:INVOKE]-(n:Method)\n"
        f"WHERE a.signature = '{signature}'\n"
        f"and n.signature <> '{signature}'\n"
        "RETURN n"
    )


def LOCAL_VARIABLE_QUERY(signature):
    """
    Find local variables defined in the function
    :param signature: signature of the function node
    :return:
    """
    return (
        "MATCH (a:Method)-[r:CONTAIN]-(n:LocalVariable)\n"
        f"WHERE a.signature = '{signature}'\n"
        "RETURN n"
    )

def PARENT_CLASS_QUERY(full_qualified_name):
    """
    Find the parent class
    :param full_qualified_name: subclass name
    :return:
    """
    return (
        "MATCH (a:Clazz)-[r:EXTEND]-(n:Clazz)\n"
        f"WHERE a.full_qualified_name = '{full_qualified_name}'\n"
        "RETURN n"
    )



class Neo4jClient:
    def __init__(self,
                 uri="bolt://localhost:7687",
                 username="neo4j",
                 password="12345678"):
        """
        Initialize the Neo4j client
        :param uri: Neo4j Bolt URI (for example, "bolt://localhost:7687")
        :param username: username
        :param password: password
        """
        self.driver = GraphDatabase.driver(uri, auth=(username, password))

    def close(self):
        """
        Close the database connection
        """
        if self.driver:
            self.driver.close()

    def execute_query(self, query, parameters=None):
        """
        Execute a Cypher query and return the result
        :param query: Cypher query statement
        :param parameters: query parameters (optional)
        :return: query result
        """
        with self.driver.session() as session:
            result = session.run(query, parameters)
            return [record for record in result]

    def print_results(self, results):
        """
        Print query results
        :param results: query result list
        """
        for record in results:
            print(record)
