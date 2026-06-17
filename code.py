import pyodbc
import xml.etree.ElementTree as ET
import uuid
from collections import defaultdict
import os

class SQLDependencyAnalyzer:
    def __init__(self, connection_string, base_model_path=None):
        self.connection_string = connection_string
        self.base_model_path = base_model_path
        self.objects = {}
        self.relationships = []
        self.existing_relationships = []
        self.existing_folders = {}
        self.existing_views = {}
        self.name_to_id = {}
        self.business_actor_ids = set()
        self.existing_elements = {}
        self.base_root = None
        self.referenced_ids = set()
        self.orphaned_references = set()
        self.used_ids = set()
        self.deleted_relationship_ids = set()
        self.business_element_ids = set()

        self.existing_procedures = set()

        self.elements_by_name = {}
        self.folder_elements = defaultdict(set)

        self.namespaces = {
            'archimate': 'http://www.archimatetool.com/archimate',
            'xsi': 'http://www.w3.org/2001/XMLSchema-instance'
        }
        for prefix, uri in self.namespaces.items():
            ET.register_namespace(prefix, uri)

    def _normalize_name(self, name):
        return name.lower().strip() if name else ""

    def load_existing_model(self):
        if not self.base_model_path or not os.path.exists(self.base_model_path):
            print("Базовая модель не найдена, создаем новую модель")
            return None

        try:
            print(f"Загружаем существующую модель: {self.base_model_path}")

            with open(self.base_model_path, 'r', encoding='utf-8') as f:
                content = f.read()

            root = ET.fromstring(content)
            self._update_namespaces_from_root(root)

            self._collect_all_referenced_ids(root)

            self._load_existing_elements(root)

            self._load_existing_relationships(root)

            self._load_existing_folders_and_views(root)

            print(f"Загружено из существующей модели:")
            print(f"  Объектов: {len([o for o in self.objects.values() if o.get('source') == 'existing'])}")
            print(f"  Связей: {len([r for r in self.relationships if r.get('source') == 'existing'])}")
            print(f"  Существующих процедур: {len(self.existing_procedures)}")
            print(f"  Нормализованных имен: {len(self.elements_by_name)}")

            return root

        except Exception as e:
            print(f"Ошибка загрузки существующей модели: {e}")
            import traceback
            traceback.print_exc()
            return None

    def _collect_all_referenced_ids(self, root):
        for element in root.findall('.//element'):
            elem_id = element.get('id')
            if elem_id:
                self.referenced_ids.add(elem_id)

        for relationship in root.findall('.//element[@source]'):
            source_id = relationship.get('source')
            target_id = relationship.get('target')
            rel_id = relationship.get('id')
            if source_id:
                self.referenced_ids.add(source_id)
            if target_id:
                self.referenced_ids.add(target_id)
            if rel_id:
                self.referenced_ids.add(rel_id)

        for view in root.findall('.//child'):
            archimate_element = view.get('archimateElement')
            if archimate_element:
                self.referenced_ids.add(archimate_element)

        for connection in root.findall('.//connection'):
            source_id = connection.get('source')
            target_id = connection.get('target')
            relationship_id = connection.get('archimateRelationship')
            connection_id = connection.get('id')
            if source_id:
                self.referenced_ids.add(source_id)
            if target_id:
                self.referenced_ids.add(target_id)
            if relationship_id:
                self.referenced_ids.add(relationship_id)
            if connection_id:
                self.referenced_ids.add(connection_id)

    def _cleanup_orphaned_references(self, root):
        print("Очистка потерянных ссылок в представлениях...")

        existing_ids = set()
        for element in root.findall('.//element'):
            elem_id = element.get('id')
            if elem_id and elem_id not in self.business_actor_ids:
                existing_ids.add(elem_id)

        views_cleaned = 0
        for view in root.findall('.//element'):
            if self._get_element_type(view) == 'ArchimateDiagramModel':
                self._cleanup_view_references(view, existing_ids)
                views_cleaned += 1

        print(f"Очищено представлений: {views_cleaned}")
        print(f"Найдено потерянных ссылок: {len(self.orphaned_references)}")

    def _cleanup_view_references(self, view_element, existing_ids):
        children_to_remove = []
        for child in view_element.findall('child'):
            archimate_element = child.get('archimateElement')

            should_remove = False
            if archimate_element and archimate_element not in existing_ids and archimate_element not in self.business_element_ids:
                should_remove = True
                self.orphaned_references.add(archimate_element)

            for attr_name in ['targetConnections', 'sourceConnections']:
                connections = child.get(attr_name, '')
                if connections:
                    connection_ids = connections.split()
                    valid_connections = [conn_id for conn_id in connection_ids
                                         if conn_id in existing_ids or conn_id in self.business_element_ids]

                    if valid_connections:
                        child.set(attr_name, ' '.join(valid_connections))
                    else:
                        child.attrib.pop(attr_name, None)

            if should_remove:
                children_to_remove.append(child)
            else:
                self._cleanup_view_references(child, existing_ids)

        for child in children_to_remove:
            view_element.remove(child)

        connections_to_remove = []
        for connection in view_element.findall('connection'):
            relationship_id = connection.get('archimateRelationship')
            source_id = connection.get('source')
            target_id = connection.get('target')
            connection_id = connection.get('id')

            remove_connection = False
            for check_id in [relationship_id, source_id, target_id]:
                if check_id and check_id not in existing_ids and check_id not in self.business_element_ids:
                    remove_connection = True
                    self.orphaned_references.add(check_id)

            if remove_connection:
                connections_to_remove.append(connection)
                if connection_id:
                    self.orphaned_references.add(connection_id)

        for connection in connections_to_remove:
            view_element.remove(connection)

    def _update_namespaces_from_root(self, root):
        for key, value in root.attrib.items():
            if key.startswith('xmlns:'):
                prefix = key[6:]
                self.namespaces[prefix] = value
                ET.register_namespace(prefix, value)
            elif key == 'xmlns':
                self.namespaces[''] = value
                ET.register_namespace('', value)

    def _get_element_type(self, element):
        xsi_type = element.get('{http://www.w3.org/2001/XMLSchema-instance}type')
        if not xsi_type:
            xsi_type = element.get('xsi:type')

        if xsi_type and ':' in xsi_type:
            return xsi_type.split(':')[-1]

        return xsi_type or ''

    def _load_existing_elements(self, root):
        for folder in root.findall('.//folder'):
            folder_type = folder.get('type', '')

            for element in folder.findall('element'):
                name = element.get('name', '')
                elem_id = element.get('id', '')
                elem_type = self._get_element_type(element)

                if element.get('source') or element.get('target'):
                    continue

                if name and elem_id and elem_type:
                    if folder_type == 'business':
                        self.business_element_ids.add(elem_id)

                    sql_type = self._map_archi_to_sql_type(elem_type)
                    norm_name = self._normalize_name(name)

                    if sql_type == 'PROCEDURE':
                        self.existing_procedures.add(name)

                    self.elements_by_name[norm_name] = {
                        'original_name': name,
                        'type': sql_type,
                        'archi_type': elem_type,
                        'id': elem_id,
                        'source': 'existing',
                        'xml_element': element,
                        'folder_type': folder_type
                    }

                    self.folder_elements[folder_type].add(norm_name)

                    self.objects[name] = {
                        'type': sql_type,
                        'archi_type': elem_type,
                        'id': elem_id,
                        'source': 'existing',
                        'xml_element': element
                    }
                    self.name_to_id[name] = elem_id
                    self.existing_elements[name] = element

                    print(
                        f"Загружен существующий объект: {name} (тип: {sql_type}, ID: {elem_id}, папка: {folder_type})")
    def _load_existing_relationships(self, root):
        for folder in root.findall('.//folder'):
            for element in folder.findall('element'):
                if element.get('source') and element.get('target'):
                    rel_id = element.get('id', '')
                    rel_type = self._get_element_type(element)
                    source_id = element.get('source', '')
                    target_id = element.get('target', '')
                    name = element.get('name', '')

                    if source_id in self.business_element_ids or target_id in self.business_element_ids:
                        self.business_element_ids.add(rel_id)

                    if rel_id and source_id and target_id:
                        self.relationships.append({
                            'id': rel_id,
                            'type': rel_type,
                            'from_id': source_id,
                            'to_id': target_id,
                            'name': name,
                            'source': 'existing',
                            'xml_element': element
                        })

    def _load_existing_folders_and_views(self, root):
        for folder in root.findall('folder'):
            folder_name = folder.get('name', '')
            folder_id = folder.get('id', '')
            folder_type = folder.get('type', '')

            if folder_name and folder_id:
                self.existing_folders[folder_name] = {
                    'id': folder_id,
                    'type': folder_type,
                    'element': folder
                }

                if folder_type == 'diagrams':
                    for view in folder.findall('element'):
                        view_name = view.get('name', '')
                        if view_name:
                            self.existing_views[view_name] = view

    def _map_archi_to_sql_type(self, archi_type):
        mapping = {
            'TechnologyFunction': 'PROCEDURE',
            'DataObject': 'USER_TABLE',
            'ApplicationFunction': 'PROCEDURE'
        }
        return mapping.get(archi_type, 'EXTERNAL')

    def connect(self):
        try:
            self.connection = pyodbc.connect(self.connection_string)
            print("Соединение с базой данных установлено")
            return True
        except Exception as e:
            print(f"Ошибка подключения к базе данных: {e}")
            return False

    def get_all_procedures(self):
        query = """
        SELECT name 
        FROM sys.procedures 
        ORDER BY name
        """

        cursor = self.connection.cursor()
        cursor.execute(query)
        all_procedures = [row[0] for row in cursor.fetchall()]
        cursor.close()

        print(f"Найдено {len(all_procedures)} процедур в базе данных")

        new_procedures = [proc for proc in all_procedures if proc not in self.existing_procedures]
        print(f"Из них новых (отсутствующих в модели): {len(new_procedures)}")

        if new_procedures:
            print(f"Новые процедуры: {new_procedures[:10]}{'...' if len(new_procedures) > 10 else ''}")

        return new_procedures

    def analyze_procedure_dependencies(self, procedure_name):
        dependency_query = """
        DECLARE @ProcedureName NVARCHAR(128) = ?;

        WITH DependencyHierarchy AS (
            -- Уровень 0: сама процедура
            SELECT 
                0 as Level,
                @ProcedureName as ObjectName,
                'PROCEDURE' as ObjectType,
                '' as DependsOn,
                '' as DependsOnType,
                @ProcedureName as RootProcedure

            UNION ALL

            -- Уровень 1: прямые зависимости процедуры
            SELECT 
                1 as Level,
                dep.referenced_entity_name as ObjectName,
                CASE 
                    WHEN o.type = 'U' THEN 'USER_TABLE'
                    WHEN o.type = 'V' THEN 'VIEW' 
                    WHEN o.type IN ('FN', 'IF', 'TF') THEN 'SQL_SCALAR_FUNCTION'
                    WHEN o.type = 'P' THEN 'PROCEDURE'
                    ELSE COALESCE(o.type_desc, 'EXTERNAL')
                END as ObjectType,
                @ProcedureName as DependsOn,
                'PROCEDURE' as DependsOnType,
                @ProcedureName as RootProcedure
            FROM sys.procedures p
            INNER JOIN sys.sql_expression_dependencies dep 
                ON p.object_id = dep.referencing_id
            LEFT JOIN sys.objects o 
                ON dep.referenced_id = o.object_id
            WHERE p.name = @ProcedureName 
              AND dep.referenced_entity_name IS NOT NULL
              AND dep.referenced_entity_name != @ProcedureName

            UNION ALL

            -- Уровень 2: зависимости зависимостей
            SELECT 
                2 as Level,
                dep2.referenced_entity_name as ObjectName,
                CASE 
                    WHEN o2.type = 'U' THEN 'USER_TABLE'
                    WHEN o2.type = 'V' THEN 'VIEW' 
                    WHEN o2.type IN ('FN', 'IF', 'TF') THEN 'SQL_SCALAR_FUNCTION'
                    WHEN o2.type = 'P' THEN 'PROCEDURE'
                    ELSE COALESCE(o2.type_desc, 'EXTERNAL')
                END as ObjectType,
                dep1.referenced_entity_name as DependsOn,
                CASE 
                    WHEN o1.type = 'U' THEN 'USER_TABLE'
                    WHEN o1.type = 'V' THEN 'VIEW' 
                    WHEN o1.type IN ('FN', 'IF', 'TF') THEN 'SQL_SCALAR_FUNCTION'
                    WHEN o1.type = 'P' THEN 'PROCEDURE'
                    ELSE COALESCE(o1.type_desc, 'EXTERNAL')
                END as DependsOnType,
                @ProcedureName as RootProcedure
            FROM sys.procedures p
            INNER JOIN sys.sql_expression_dependencies dep1 
                ON p.object_id = dep1.referencing_id
            LEFT JOIN sys.objects o1 
                ON dep1.referenced_id = o1.object_id
            LEFT JOIN sys.sql_expression_dependencies dep2 
                ON o1.object_id = dep2.referencing_id
            LEFT JOIN sys.objects o2 
                ON dep2.referenced_id = o2.object_id
            WHERE p.name = @ProcedureName 
              AND dep1.referenced_entity_name IS NOT NULL
              AND dep2.referenced_entity_name IS NOT NULL
              AND dep2.referenced_entity_name != dep1.referenced_entity_name
              AND dep2.referenced_entity_name != @ProcedureName
        )
        SELECT DISTINCT
            Level,
            ObjectName,
            ObjectType,
            DependsOn,
            DependsOnType
        FROM DependencyHierarchy
        WHERE ObjectName != ''
        ORDER BY Level, ObjectName
        """

        cursor = self.connection.cursor()
        cursor.execute(dependency_query, procedure_name)
        results = cursor.fetchall()
        cursor.close()

        return results

    def map_sql_type_to_archi(self, sql_type):
        mapping = {
            'PROCEDURE': 'TechnologyFunction',
            'USER_TABLE': 'DataObject',
            'VIEW': 'TechnologyFunction',
            'SQL_SCALAR_FUNCTION': 'TechnologyFunction',
            'EXTERNAL': 'DataObject'
        }
        return mapping.get(sql_type, 'DataObject')

    def determine_relationship_type(self, from_type, to_type):
        if from_type == 'PROCEDURE' and to_type == 'USER_TABLE':
            return 'AccessRelationship'
        elif from_type in ['VIEW', 'SQL_SCALAR_FUNCTION'] and to_type == 'PROCEDURE':
            return 'ServingRelationship'
        elif from_type == 'PROCEDURE' and to_type == 'PROCEDURE':
            return 'TriggeringRelationship'
        else:
            return 'AssociationRelationship'

    def determine_access_type(self, procedure_name, table_name):
        return 'read'

    def create_or_get_object(self, obj_name, obj_type):
        norm_name = self._normalize_name(obj_name)

        if norm_name in self.elements_by_name:
            existing_info = self.elements_by_name[norm_name]
            existing_obj = {
                'type': existing_info['type'],
                'archi_type': existing_info['archi_type'],
                'id': existing_info['id'],
                'source': existing_info['source']
            }

            if existing_info['type'] == obj_type:
                print(f"Используется существующий объект: {existing_info['original_name']} (ID: {existing_info['id']})")
                return existing_obj
            else:
                print(
                    f"ВНИМАНИЕ: Объект {existing_info['original_name']} найден с другим типом: {existing_info['type']} vs {obj_type}")
                return existing_obj

        if obj_name in self.objects:
            existing_obj = self.objects[obj_name]
            if existing_obj['type'] == obj_type:
                print(f"Используется ранее созданный объект: {obj_name} (ID: {existing_obj['id']})")
                return existing_obj

        while True:
            obj_id = f"id-{uuid.uuid4().hex[:8]}"
            if obj_id not in self.used_ids:
                self.used_ids.add(obj_id)
                break

        new_obj = {
            'type': obj_type,
            'archi_type': self.map_sql_type_to_archi(obj_type),
            'id': obj_id,
            'source': 'new'
        }

        self.objects[obj_name] = new_obj
        self.name_to_id[obj_name] = obj_id

        self.elements_by_name[norm_name] = {
            'original_name': obj_name,
            'type': obj_type,
            'archi_type': new_obj['archi_type'],
            'id': obj_id,
            'source': 'new',
            'xml_element': None,
            'folder_type': None
        }

        print(f"Создан новый объект: {obj_name} (тип: {obj_type}, ID: {obj_id})")
        return new_obj

    def create_relationship(self, from_obj_name, to_obj_name, from_type, to_type):
        from_obj = self.create_or_get_object(from_obj_name, from_type)
        to_obj = self.create_or_get_object(to_obj_name, to_type)

        from_id = from_obj['id']
        to_id = to_obj['id']

        rel_type = self.determine_relationship_type(from_type, to_type)

        if rel_type == 'ServingRelationship':
            actual_from_id = to_id
            actual_to_id = from_id
            rel_name = 'serves'
        elif rel_type == 'AccessRelationship':
            actual_from_id = from_id
            actual_to_id = to_id
            rel_name = self.determine_access_type(from_obj_name, to_obj_name)
        elif rel_type == 'TriggeringRelationship':
            actual_from_id = from_id
            actual_to_id = to_id
            rel_name = 'triggers'
        else:
            actual_from_id = from_id
            actual_to_id = to_id
            rel_name = 'associates'

        for existing_rel in self.relationships:
            if (existing_rel['from_id'] == actual_from_id and
                    existing_rel['to_id'] == actual_to_id and
                    existing_rel['type'] == rel_type):
                print(f"Связь уже существует: {from_obj_name} -> {to_obj_name} ({rel_type})")
                return existing_rel

        relationship = {
            'id': f"id-{uuid.uuid4().hex[:8]}",
            'type': rel_type,
            'from_id': actual_from_id,
            'to_id': actual_to_id,
            'name': rel_name,
            'source': 'new'
        }

        self.relationships.append(relationship)
        print(f"Создана связь: {from_obj_name} -> {to_obj_name} ({rel_type}: {rel_name})")

        return relationship

    def process_all_procedures(self):
        new_procedures = self.get_all_procedures()

        if not new_procedures:
            print("Новых процедур не найдено!")
            return

        print(f"\n=== АНАЛИЗ {len(new_procedures)} НОВЫХ ПРОЦЕДУР ===")

        done_objects = set()
        done_rels = set()

        for proc_name in new_procedures:
            print(f"\nАнализ процедуры: {proc_name}")
            dependencies = self.analyze_procedure_dependencies(proc_name)

            if not dependencies:
                print(f"  Зависимости не найдены")
                self.create_or_get_object(proc_name, 'PROCEDURE')
                continue

            print(f"  Найдено зависимостей: {len(dependencies)}")

            for dep in dependencies:
                level, obj_name, obj_type, depends_on, depends_on_type = dep

                if obj_name not in done_objects:
                    self.create_or_get_object(obj_name, obj_type)
                    done_objects.add(obj_name)

                if depends_on and obj_name != depends_on:
                    rel_key = (depends_on, obj_name, depends_on_type, obj_type)
                    if rel_key not in done_rels:
                        self.create_relationship(depends_on, obj_name, depends_on_type, obj_type)
                        done_rels.add(rel_key)

        print(f"\n=== РЕЗУЛЬТАТЫ ОБРАБОТКИ ===")
        print(f"Всего объектов в модели: {len(self.objects)}")
        print(f"Новых объектов создано: {len([o for o in self.objects.values() if o.get('source') == 'new'])}")
        print(f"Всего связей в модели: {len(self.relationships)}")
        print(f"Новых связей создано: {len([r for r in self.relationships if r.get('source') == 'new'])}")

    def generate_merged_archimate_file(self, output_filename='merged_sql_dependencies.archimate'):
        print(f"\nГенерация модели: {output_filename}")

        print(f"Всего объектов: {len(self.objects)}")
        print(f"Всего связей: {len(self.relationships)}")

        if self.base_root is not None:
            root = self.base_root
            root.set('name', 'SQL Dependencies')
        else:
            root = ET.Element('archimate:model')
            root.set('xmlns:archimate', 'http://www.archimatetool.com/archimate')
            root.set('xmlns:xsi', 'http://www.w3.org/2001/XMLSchema-instance')
            root.set('xsi:schemaLocation',
                     'http://www.archimatetool.com/archimate http://www.archimatetool.com/archimate/archimate_v5.0.xsd')
            root.set('name', 'SQL Dependencies')
            root.set('id', f"id-{uuid.uuid4().hex}")
            root.set('version', '5.0.0')
            purpose = ET.SubElement(root, 'purpose')
            purpose.text = 'SQL Server dependency analysis exported to ArchiMate'

        tech_folder = None
        business_folder = None
        application_folder = None
        relations_folder = None

        for folder in root.findall('folder'):
            folder_type = folder.get('type', '')
            if folder_type == 'technology':
                tech_folder = folder
            elif folder_type == 'business':
                business_folder = folder
            elif folder_type == 'application':
                application_folder = folder
            elif folder_type == 'relations':
                relations_folder = folder

        if not tech_folder:
            tech_folder = ET.SubElement(root, 'folder')
            tech_folder.set('name', 'Technology')
            tech_folder.set('id', f"id-{uuid.uuid4().hex}")
            tech_folder.set('type', 'technology')

        if not application_folder:
            application_folder = ET.SubElement(root, 'folder')
            application_folder.set('name', 'Application')
            application_folder.set('id', f"id-{uuid.uuid4().hex}")
            application_folder.set('type', 'application')

        if not relations_folder:
            relations_folder = ET.SubElement(root, 'folder')
            relations_folder.set('name', 'Relations')
            relations_folder.set('id', f"id-{uuid.uuid4().hex}")
            relations_folder.set('type', 'relations')

        seen_ids = set()

        folders_to_index = [tech_folder, application_folder, relations_folder]
        if business_folder:
            folders_to_index.append(business_folder)

        for folder in folders_to_index:
            for element in folder.findall('element'):
                elem_id = element.get('id', '')
                if elem_id:
                    seen_ids.add(elem_id)

        added_objects = 0
        skipped_objects = 0

        for obj_name, obj_info in self.objects.items():
            if obj_info.get('source') == 'new':
                obj_id = obj_info.get('id')
                norm_name = self._normalize_name(obj_name)

                if obj_id in seen_ids:
                    print(f"ПРОПУСК: Элемент с ID {obj_id} уже существует в модели")
                    skipped_objects += 1
                    continue

                archi_type = obj_info.get('archi_type')
                sql_type = obj_info.get('type')

                if not archi_type:
                    print(f"Пропущен объект без типа: {obj_name}")
                    skipped_objects += 1
                    continue

                if archi_type == 'TechnologyFunction':
                    target_folder = tech_folder
                    target_folder_type = 'technology'
                elif archi_type == 'DataObject':
                    if sql_type == 'USER_TABLE':
                        target_folder = application_folder
                        target_folder_type = 'application'
                    else:
                        target_folder = application_folder
                        target_folder_type = 'application'
                else:
                    target_folder = application_folder
                    target_folder_type = 'application'

                if norm_name in self.folder_elements.get(target_folder_type, set()):
                    existing_element = self.elements_by_name[norm_name]
                    print(
                        f"ПРОПУСК ДУБЛИРОВАНИЯ: Объект '{obj_name}' уже существует как '{existing_element['original_name']}' в папке {target_folder_type}")
                    skipped_objects += 1
                    continue

                element = ET.SubElement(target_folder, 'element')
                element.set('{http://www.w3.org/2001/XMLSchema-instance}type', f"archimate:{archi_type}")
                element.set('name', obj_name)
                element.set('id', obj_info['id'])

                doc = ET.SubElement(element, 'documentation')
                doc.text = f"SQL Server {sql_type}: {obj_name} (New) - Added to {target_folder_type.title()} folder"

                seen_ids.add(obj_id)
                self.folder_elements[target_folder_type].add(norm_name)
                added_objects += 1

                print(f"Добавлен объект: {obj_name} в папку {target_folder_type}")

        added_relationships = 0
        skipped_relationships = 0

        for rel in self.relationships:
            if rel.get('source') == 'new':
                rel_id = rel.get('id')

                if rel_id in seen_ids:
                    print(f"ПРОПУСК: Связь с ID {rel_id} уже существует в модели")
                    skipped_relationships += 1
                    continue

                duplicate_found = False
                for existing_rel in self.relationships:
                    if (existing_rel.get('source') == 'existing' and
                            existing_rel.get('from_id') == rel.get('from_id') and
                            existing_rel.get('to_id') == rel.get('to_id') and
                            existing_rel.get('type') == rel.get('type')):
                        print(f"ПРОПУСК ДУБЛИРОВАНИЯ: Связь уже существует")
                        duplicate_found = True
                        break

                if duplicate_found:
                    skipped_relationships += 1
                    continue

                relationship = ET.SubElement(relations_folder, 'element')
                relationship.set('{http://www.w3.org/2001/XMLSchema-instance}type', f"archimate:{rel['type']}")
                relationship.set('id', rel['id'])
                relationship.set('source', rel['from_id'])
                relationship.set('target', rel['to_id'])
                if rel.get('name'):
                    relationship.set('name', rel['name'])

                seen_ids.add(rel_id)
                added_relationships += 1

        print("Существующие представления сохранены без изменений")

        self._prettify_xml(root)
        tree = ET.ElementTree(root)
        with open(output_filename, 'wb') as f:
            tree.write(f, encoding='utf-8', xml_declaration=True)

        print(f"Объединенная модель сохранена: {output_filename}")
        print(f"Добавлено новых объектов: {added_objects}")
        print(f"Пропущено дублирующихся объектов: {skipped_objects}")
        print(f"Добавлено новых связей: {added_relationships}")
        print(f"Пропущено дублирующихся связей: {skipped_relationships}")
        print("Размещение объектов по папкам завершено")

    def _prettify_xml(self, elem, level=0):
        i = "\n" + level * "  "
        if len(elem):
            if not elem.text or not elem.text.strip():
                elem.text = i + "  "
            if not elem.tail or not elem.tail.strip():
                elem.tail = i
            for child in elem:
                self._prettify_xml(child, level + 1)
            if not child.tail or not child.tail.strip():
                child.tail = i
        else:
            if level and (not elem.tail or not elem.tail.strip()):
                elem.tail = i

    def close(self):
        if hasattr(self, 'connection'):
            self.connection.close()
            print("Соединение с базой данных закрыто")

def main():
    # Соединение с БД
    connection_string = (
        "DRIVER={ODBC Driver 17 for SQL Server};"
        "SERVER=;"
        "DATABASE=;"
        "Trusted_Connection=yes;"
    )
    # Путь к файлу .archimate
    base_model_path = None

    try:
        analyzer = SQLDependencyAnalyzer(connection_string, base_model_path)

        analyzer.base_root = analyzer.load_existing_model()

        if not analyzer.connect():
            return

        analyzer.process_all_procedures()
        analyzer.generate_merged_archimate_file()
        analyzer.close()

    except Exception as e:
        print(f"Ошибка выполнения: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()